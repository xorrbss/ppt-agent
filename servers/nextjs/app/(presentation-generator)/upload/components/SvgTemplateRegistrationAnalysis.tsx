"use client";

import type { ReactNode } from "react";
import { useLocale, useTranslations } from "next-intl";
import { resolveBackendAssetUrl } from "@/utils/api";
import { templateIssueText } from "../../services/api/svg-template-status";
import { svgTemplateReadiness } from "./svgTemplateReadiness";
import type {
  SvgTemplateAnalyzedPageRole,
  SvgTemplateDesignExtraction,
  SvgTemplatePageRole,
  SvgTemplateRegistrationAnalysis as Analysis,
} from "../../services/api/svg-templates";

const ko = {
  title: "등록 초안 분석",
  readiness: "등록 준비도",
  basisNote: "분석된 프레임 기준입니다. 미리보기는 주소가 있는 수 / 확인 가능한 수이며, 디자인 평가나 발행 판정이 아닙니다.",
  unmeasured: "미측정",
  roleTip: "필요한 역할만 예시를 추가하거나 페이지 분류를 확인하세요.",
  actions: {
    blocked: "등록 불가 사유를 검토 항목에서 확인하세요.",
    missingSource: "원본 미리보기가 없습니다. 원본 파일과 분석 결과를 확인하세요.",
    missingFrame: "프레임 미리보기가 없습니다. 고정 요소를 확인하고 다시 분석하세요.",
    compare: "원본과 프레임을 비교해 고정 요소와 본문 영역을 검토하세요.",
    noRecord: "검토 기록이 없습니다. 원본과 프레임을 대조하세요.",
    warnings: "검토 항목에서 페이지별 경고를 확인하세요.",
  },
  unsaved: "편집 중인 내용은 저장 후 다시 분석하면 이 결과에 반영됩니다.",
  design: "디자인 시스템",
  fixed: "고정 프레임",
  pages: "페이지 역할",
  body: "본문 패턴",
  components: "컴포넌트",
  references: "원본 참고 자료",
  warnings: "검토 항목",
  none: "분석에서 확인된 항목이 없습니다.",
  palette: "색상",
  fonts: "글꼴 및 굵기",
  hierarchy: "텍스트 위계",
  noExamples: "분석한 페이지에서 예시를 찾지 못한 역할",
  repeatedRoles: "여러 장에서 확인한 역할",
  distribution: "제목으로 추정한 역할을 포함한 분포입니다.",
  source: "원본 페이지",
  frameRole: "등록 프레임 역할",
  analyzedRole: "분석 역할",
  basis: "분류 근거",
  fromFrame: "등록 프레임 역할",
  fromTitle: "원본 제목으로 추정",
  elements: "고정 요소",
  master: "마스터",
  layout: "레이아웃",
  repeated: "반복 요소",
  fields: "동적 필드",
  bodyRegion: "본문 영역",
  bounds: "본문 요소 위치",
  xmlKinds: "원본 요소 유형",
  bodyItems: "본문 예시 요소",
  charts: "차트 유형",
  styleBasis: "스타일 집계",
  bodyBasis: "본문에서 확인",
  approxPreview: "미리보기가 근사 렌더링되었습니다.",
  bodyEvidenceMissing: "이 페이지의 본문 분석 자료가 없습니다.",
  designSourceMismatch: "초안 원본과 디자인 분석의 출처가 일치하지 않습니다.",
  reviewSourceMismatch: "초안 원본과 검토 자료의 출처가 일치하지 않습니다.",
  sourcePreview: "원본 미리보기",
  framePreview: "고정 프레임 미리보기",
  statuses: {
    blocked: "등록 불가",
    "review-required": "검토 필요",
    approved: "검토 승인",
  },
  noReview: "검토 기록 없음",
  roles: {
    cover: "표지", agenda: "목차", section: "구분 장표", content: "본문",
    summary: "요약", closing: "마무리", appendix: "부록",
  },
};

const en: typeof ko = {
  readiness: "Registration readiness",
  basisNote: "Based on analyzed frames. Previews show linked URLs / measurable frames. This does not rate design quality or determine publication eligibility.",
  unmeasured: "Not measured",
  roleTip: "Check page classifications or add examples for roles you need.",
  actions: {
    blocked: "Check the review items for registration blockers.",
    missingSource: "Source preview missing. Check the original file and analysis.",
    missingFrame: "Frame preview missing. Check fixed elements and rerun analysis.",
    compare: "Compare the source and frame to verify fixed elements and the body area.",
    noRecord: "No review record. Compare the frame with the source.",
    warnings: "Check page warnings in the review items.",
  },
  title: "Registration draft analysis",
  unsaved: "Save and re-analyze to include your edits in these results.",
  design: "Design system",
  fixed: "Fixed frames",
  pages: "Page roles",
  body: "Body patterns",
  components: "Components",
  references: "Source references",
  warnings: "Review items",
  none: "The analysis found no items.",
  palette: "Colors",
  fonts: "Fonts and weights",
  hierarchy: "Text hierarchy",
  noExamples: "Roles with no examples in the analyzed pages",
  repeatedRoles: "Roles found on multiple pages",
  distribution: "The distribution includes roles inferred from titles.",
  source: "Source page",
  frameRole: "Registration frame role",
  analyzedRole: "Analyzed role",
  basis: "Evidence",
  fromFrame: "Registration frame role",
  fromTitle: "Inferred from source title",
  elements: "Fixed elements",
  master: "Master",
  layout: "Layout",
  repeated: "Repeated elements",
  fields: "Dynamic fields",
  bodyRegion: "Body region",
  bounds: "Body element positions",
  xmlKinds: "Source element types",
  bodyItems: "Body example elements",
  charts: "Chart types",
  styleBasis: "Style counts",
  bodyBasis: "Observed in body",
  approxPreview: "Preview rendering is approximate.",
  bodyEvidenceMissing: "No body analysis is available for this page.",
  designSourceMismatch: "The design analysis and draft refer to different sources.",
  reviewSourceMismatch: "The review evidence and draft refer to different sources.",
  sourcePreview: "Source preview",
  framePreview: "Fixed frame preview",
  statuses: {
    blocked: "Registration blocked",
    "review-required": "Review required",
    approved: "Review approved",
  },
  noReview: "No review on record",
  roles: {
    cover: "Cover", agenda: "Agenda", section: "Section divider", content: "Content",
    summary: "Summary", closing: "Closing", appendix: "Appendix",
  },
};

const frameRoleMessages = {
  cover: "reviewRoleCover",
  contents: "reviewRoleContents",
  section: "reviewRoleSection",
  body: "reviewRoleBody",
  ending: "reviewRoleEnding",
} as const satisfies Record<SvgTemplatePageRole, string>;

function AnalysisSection({ title, children, expanded }: { title: string; children: ReactNode; expanded?: boolean }) {
  return (
    <details className="rounded-md border bg-background px-3 py-2" open={expanded}>
      <summary className="cursor-pointer text-sm font-medium">{title}</summary>
      <div className="mt-2 space-y-2 text-xs">{children}</div>
    </details>
  );
}

function EvidenceList({ label, items, empty }: { label: string; items: ReactNode[]; empty: string }) {
  return (
    <div className="space-y-1">
      <p className="font-medium">{label}</p>
      {items.length ? <ul className="flex flex-wrap gap-1.5">{items.map((item, index) => (
        <li key={index} className="break-words rounded border px-2 py-1">{item}</li>
      ))}</ul> : <p className="text-muted-foreground">{empty}</p>}
    </div>
  );
}

function DesignExtractionReview({ extraction }: { extraction: SvgTemplateDesignExtraction }) {
  const locale = useLocale();
  const english = locale.startsWith("en");
  const copy = english ? en : ko;
  const t = useTranslations("svgTemplatePicker");
  const format = new Intl.NumberFormat(locale).format;
  const labels = english ? {
    title: "Design extraction", pages: "Pages", objects: "Objects", groups: "Groups",
    patterns: "Patterns", verified: "Structurally consistent", unsupported: "Unsupported",
    representative: "Representative", train: "Training", test: "Holdout", slots: "Slots",
    types: "Types", warnings: "Warnings", review: "Review needed", unknown: "Unmapped",
    fit: "Original text · overflow", fonts: "Original text · unverified", long: "150% sample · overflow risk",
    adjusted: "Text elements changed / total", protected: "Protected from edits",
    images: "Images verified unchanged", risk: "At-risk slots",
    held: "Automatic edits paused. Original layout retained.",
    note: "The original text columns estimate fit in the selected layout. The 150% sample tests longer text in the original layout. A dash means no measurement.",
    scopeNote: "A slot that may overflow with sample text counts once, even if several tests flag it. The original text may still fit. Check cropping separately for preserved images.",
  } : {
    title: "디자인 추출 결과", pages: "페이지", objects: "개체", groups: "그룹",
    patterns: "패턴", verified: "구조 일치", unsupported: "미지원",
    representative: "대표", train: "학습용", test: "검증용", slots: "슬롯",
    types: "유형 수", warnings: "경고", review: "검토 필요", unknown: "미분류",
    fit: "원문 넘침 추정", fonts: "원문 배치 미확인", long: "150% 문구 넘침 위험",
    adjusted: "보정한 글자 영역 / 전체", protected: "수정 제한",
    images: "보정 전후 동일한 이미지", risk: "교체 위험 영역",
    held: "자동 보정을 보류하고 원본 배치를 유지했습니다.",
    note: "원문 넘침은 선택한 배치에서 추정합니다. 150% 검사는 원본 배치에 긴 시험 문구를 넣은 결과입니다. 대시는 측정값이 없다는 뜻입니다.",
    scopeNote: "원문이 들어맞아도 시험 문구는 넘칠 수 있습니다. 여러 검사에서 같은 영역에 위험이 나타나면 한 번만 셉니다. 유지한 이미지도 잘림 여부를 따로 확인하세요.",
  };
  const roles = new Map<string, string>(Object.entries(copy.roles));
  for (const [key, message] of Object.entries(frameRoleMessages)) {
    if (!roles.has(key)) roles.set(key, t(message));
  }
  const showScope = extraction.pages.some(page => page.qualitySelection?.scope);
  const hasUnverifiedObjects = (page: SvgTemplateDesignExtraction["pages"][number]) =>
    page.qualitySelection?.limits?.some(limit => limit === "chart_data" || limit === "table_cells");
  const needsReview = (page: SvgTemplateDesignExtraction["pages"][number]) =>
    hasUnverifiedObjects(page) || page.unsupported > 0 || page.warnings.length > 0 || !roles.has(page.role) || !page.types.length ||
    (page.qualitySelection?.scope?.stressRisk ?? 0) > 0 || (page.layout?.overflow ?? 0) > 0 ||
    (page.layout?.unverified ?? 0) > 0 || (page.layout?.longOverflow ?? 0) > 0;
  const review = extraction.unsupportedCount > 0 || extraction.verifiedPageCount < extraction.pageCount ||
    extraction.pages.some(needsReview);
  const summary = [
    labels.title, `${labels.pages} ${format(extraction.pageCount)}`,
    `${labels.verified} ${format(extraction.verifiedPageCount)}/${format(extraction.pageCount)}`,
    ...(review ? [labels.review] : []),
  ].join(" · ");
  const metrics = [
    [labels.objects, extraction.objectCount], [labels.groups, extraction.groupCount],
    [labels.patterns, extraction.patternCount], [labels.unsupported, extraction.unsupportedCount],
    [labels.train, extraction.holdout.trainCount], [labels.test, extraction.holdout.testCount],
  ] as const;
  const representatives = new Set(extraction.representativePages);
  const showSelection = extraction.pages.some(page => page.qualitySelection);
  const limits = english
    ? { structure: "Check object mapping", image_crop: "Check image cropping", replacement: "Check replacement text",
        chart_data: "Chart source data or rendering could not be verified.",
        table_cells: "Table cells or the starting cells of merged ranges could not be verified.",
        replacement_overflow: "Sample text may overflow", source_fit: "Check original text fit", text_measurement: "Check text size and contrast" }
    : { structure: "개체 연결 확인", image_crop: "이미지 자르기 확인", replacement: "교체 문구 확인",
        chart_data: "차트 원본 데이터 또는 차트 표시 결과를 확인할 수 없습니다.",
        table_cells: "표의 셀 또는 병합 영역의 기준 셀을 확인할 수 없습니다.",
        replacement_overflow: "시험 문구 넘침 위험", source_fit: "원문 배치 확인", text_measurement: "글자 크기와 대비 확인" };
  const selection = english
    ? { source: "Original", tidy: "Tidied", enhance: "Enhanced", missing_replay: "No replay",
        source_unverified: "Unverified", tie: "Tied", no_safe_gain: "No proven gain", strict_gain: "Improved" }
    : { source: "원본 유지", tidy: "정돈", enhance: "강화", missing_replay: "재현 기록 없음",
        source_unverified: "원본 미검증", tie: "동점", no_safe_gain: "개선 근거 부족", strict_gain: "개선 확인" };

  return (
    <AnalysisSection title={summary}>
      <dl className="flex flex-wrap gap-x-4 gap-y-1 tabular-nums">
        {metrics.map(([label, value]) => (
          <div key={label} className="flex gap-1">
            <dt className="text-muted-foreground">{label}</dt>
            <dd className="font-medium">{format(value)}</dd>
          </div>
        ))}
      </dl>
      {extraction.visualReviewPages && extraction.visualReviewPages.length > 0 && (
        <p className="text-muted-foreground">
          {english
            ? `AI reviewed ${format(extraction.visualReviewPages.length)} of ${format(extraction.pageCount)} pages. Original page numbers are shown below.`
            : `AI가 총 ${format(extraction.pageCount)}쪽 중 ${format(extraction.visualReviewPages.length)}쪽의 디자인을 분석했습니다. 아래는 원본 쪽 번호입니다.`}
          {" "}{extraction.visualReviewPages.map(i => format(i + 1)).join(", ")}
        </p>
      )}
      <p className="text-muted-foreground">{labels.note}</p>
      {showScope && <p className="text-muted-foreground">{labels.scopeNote}</p>}
      <div className="max-h-64 overflow-auto" role="region" aria-label={labels.title} tabIndex={0}>
        <table className="w-full whitespace-nowrap text-left tabular-nums">
          <caption className="sr-only">{labels.title}</caption>
          <thead className="sticky top-0 z-10 bg-background">
            <tr>
              {[copy.source, copy.analyzedRole, ...(showSelection ? [english ? "Design choice" : "디자인 선택"] : []),
                ...(showScope ? [labels.adjusted, labels.images] : []),
                labels.fit, labels.fonts, ...(showScope ? [labels.risk] : []), labels.long,
                labels.types, labels.objects, labels.groups, labels.slots, labels.unsupported, labels.warnings].map((label, index) => (
                <th key={label} scope="col" className={`px-2 py-1 font-medium ${index === 0 ? "sticky left-0 bg-background" : ""}`}>{label}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {extraction.pages.map(page => {
              const scope = page.qualitySelection?.scope;
              return (
                <tr key={page.sourcePage} className="border-t">
                  <th scope="row" className="sticky left-0 max-w-32 whitespace-normal bg-background px-2 py-1 font-medium">
                    {t("reviewSourceLegend", { page: page.sourcePage + 1 })}
                    {(page.representative || representatives.has(page.sourcePage)) && ` · ${labels.representative}`}
                    {needsReview(page) && <span className="ml-2 font-semibold text-amber-800 dark:text-amber-300">{labels.review}</span>}
                  </th>
                  <td className="px-2 py-1">{roles.get(page.role) ?? labels.unknown}</td>
                  {showSelection && (
                    <td className="px-2 py-1">
                      {page.qualitySelection ? (
                        <>
                          {selection[page.qualitySelection.selected]}
                          <span className="ml-2 text-muted-foreground">{selection[page.qualitySelection.reason]}</span>
                          {page.qualitySelection.limits?.map(limit => (
                            <span key={limit} className="block max-w-64 whitespace-normal text-xs text-amber-800 dark:text-amber-300">{limits[limit]}</span>
                          ))}
                          {hasUnverifiedObjects(page) && page.qualitySelection.selected === "source" && (
                            <span className="block max-w-64 whitespace-normal font-medium">{labels.held}</span>
                          )}
                        </>
                      ) : "—"}
                    </td>
                  )}
                  {showScope && (
                    <>
                      <td className="px-2 py-1">
                        {scope ? <>
                          {format(scope.improvedText)} / {format(scope.totalText)}
                          <span className="block text-muted-foreground">{labels.protected} {format(scope.protectedText)}</span>
                        </> : "—"}
                      </td>
                      <td className="px-2 py-1">{scope && scope.improvedText > 0 ? format(scope.preservedImages) : "—"}</td>
                    </>
                  )}
                  {[page.layout?.overflow, page.layout?.unverified, ...(showScope ? [scope?.stressRisk] : []), page.layout?.longOverflow].map((count, i) => (
                    <td key={i} className={count ? "px-2 py-1 font-semibold text-amber-800 dark:text-amber-300" : "px-2 py-1"}>
                      {count == null ? "—" : format(count)}
                    </td>
                  ))}
                  <td className="px-2 py-1">{format(page.types.length)}</td>
                  <td className="px-2 py-1">{format(page.objects)}</td>
                  <td className="px-2 py-1">{format(page.groups)}</td>
                  <td className="px-2 py-1">{format(page.slots)}</td>
                  <td className="px-2 py-1">{format(page.unsupported)}</td>
                  <td className="px-2 py-1">{format(page.warnings.length)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </AnalysisSection>
  );
}

export default function SvgTemplateRegistrationAnalysis({ analysis, previews, hasUnsavedEdits, representativeFrameId }: {
  representativeFrameId?: string;
  analysis?: Analysis | null;
  previews?: Record<string, string>;
  hasUnsavedEdits: boolean;
}) {
  const locale = useLocale();
  const copy = locale.startsWith("en") ? en : ko;
  const t = useTranslations("svgTemplatePicker");
  if (!analysis?.designSystem?.palette || !analysis.designSystem.fonts || !analysis.designSystem.textHierarchy ||
      !analysis.pageRoles?.pages || !analysis.pageRoles.missing || !analysis.pageRoles.duplicates || !analysis.fixedFrames ||
      !analysis.references || !analysis.warnings || !analysis.bodyPatterns || !analysis.components) {
    return <p className="text-xs text-muted-foreground">{copy.readiness} · {copy.unmeasured}</p>;
  }
  const numbers = new Intl.NumberFormat(locale);
  const sourcePage = (index: number) => t("reviewSourceLegend", { page: index + 1 });
  const roles = Object.keys(copy.roles) as SvgTemplateAnalyzedPageRole[];
  const { designSystem, fixedFrames, pageRoles, bodyPatterns, components, references, warnings } = analysis;
  const { total, review, source, frame, issues } = svgTemplateReadiness(analysis, previews);
  const coverage = ({ available, measured }: typeof source) => measured
    ? `${numbers.format(available)} / ${numbers.format(measured)}${measured < total ? ` · ${copy.unmeasured} ${numbers.format(total - measured)}` : ""}`
    : copy.unmeasured;
  const representative = references.find(item => item.frameId === representativeFrameId);
  const preview = representative?.framePreviewKey ? previews?.[representative.framePreviewKey] :
    representative?.sourcePreviewKey ? previews?.[representative.sourcePreviewKey] : undefined;
  const metrics = [
    [copy.palette, designSystem.palette.length],
    [copy.fonts, designSystem.fonts.length],
    [copy.repeated, fixedFrames.reduce((sum, frame) => sum + frame.repeatedCount, 0)],
    ...["table", "chart"].map(kind => [
      locale.startsWith("en") ? kind : kind === "table" ? "표" : "차트",
      components.filter(item => item.kind === kind).reduce((sum, item) => sum + item.count, 0) || "—",
    ] as const),
  ] as const;
  const counts = (values: Record<string, number>) => Object.entries(values).map(([kind, count]) => `${kind} × ${numbers.format(count)}`);
  const pageByFrame = new Map(pageRoles.pages.map(page => [page.frameId, page.sourcePage]));
  const warningText: Partial<Record<string, string>> = {
    svg_template_approximate_preview: copy.approxPreview,
    svg_template_body_evidence_missing: copy.bodyEvidenceMissing,
    svg_template_design_source_mismatch: copy.designSourceMismatch,
    svg_template_review_source_mismatch: copy.reviewSourceMismatch,
  };
  const empty = <p className="text-muted-foreground">{copy.none}</p>;

  return (
    <section aria-label={copy.title} className="space-y-2 rounded-md border bg-muted/20 p-3">
      <h3 className="text-sm font-semibold">{copy.title}</h3>
      {preview && representative && <figure className="space-y-1">
        <img className="max-h-56 w-full rounded border object-contain" src={resolveBackendAssetUrl(preview)} alt={t("reviewRepresentative")} />
        <figcaption>{t("reviewRepresentative")} · {sourcePage(representative.sourcePage)}</figcaption>
      </figure>}
      <dl className="grid grid-cols-2 gap-2 text-xs sm:grid-cols-3">
        {metrics.map(([label, count]) => <div key={label} className="rounded border bg-background p-2">
          <dt>{label}</dt><dd className="text-base font-semibold">{count}</dd>
        </div>)}
      </dl>
      <p className="text-xs text-muted-foreground">{locale.startsWith("en") ? "Counts reflect analyzed examples. A dash means no evidence." : "분석 예시 기준입니다. — 표시는 확인된 근거가 없다는 뜻입니다."}</p>
      {hasUnsavedEdits ? <p className="text-xs text-muted-foreground">{copy.unsaved}</p> : null}

      <section className="space-y-2 rounded border bg-background p-3 text-xs">
        <h4 className="font-semibold">{copy.readiness} · {copy.fixed} {total ? numbers.format(total) : copy.unmeasured}</h4>
        <p className="text-muted-foreground">{copy.basisNote}</p>
        {total > 0 && <>
          <dl className="grid grid-cols-2 gap-2 sm:grid-cols-3">
            {([
              [copy.statuses.approved, numbers.format(review.approved)],
              [copy.statuses["review-required"], numbers.format(review["review-required"])],
              [copy.statuses.blocked, numbers.format(review.blocked)],
              [copy.noReview, numbers.format(review.unknown)],
              [copy.sourcePreview, coverage(source)],
              [copy.framePreview, coverage(frame)],
            ] as const).map(([label, value]) => (
              <div key={label} className="rounded bg-muted/40 p-2">
                <dt>{label}</dt><dd className="font-semibold tabular-nums">{value}</dd>
              </div>
            ))}
          </dl>
          <ul className="max-h-44 space-y-1 overflow-auto">
            {(Object.keys(issues) as (keyof typeof issues)[]).map(key => issues[key].size ? (
              <li key={key}>{copy.actions[key]} <span className="text-muted-foreground">
                {Array.from(issues[key]).sort((a, b) => a - b).map(sourcePage).join(", ")}
              </span></li>
            ) : null)}
          </ul>
        </>}
        {!pageRoles.pages.length ? <p>{copy.pages} · {copy.unmeasured}</p> :
          pageRoles.missing.length ? <p className="text-amber-800 dark:text-amber-300">
            {copy.noExamples} · {pageRoles.missing.map(role => copy.roles[role]).join(", ")}. {copy.roleTip}
          </p> : null}
      </section>

      {analysis.designExtraction?.schemaVersion === "svg-design-extraction/v1" && (
        <DesignExtractionReview extraction={analysis.designExtraction} />
      )}

      <AnalysisSection title={copy.pages} expanded>
        <p className="text-muted-foreground">{copy.distribution}</p>
        <dl className="grid grid-cols-2 gap-1.5 sm:grid-cols-4">
          {roles.map(role => <div key={role} className="flex justify-between gap-2 rounded border px-2 py-1">
            <dt>{copy.roles[role]}</dt>
            <dd className="font-medium tabular-nums">{pageRoles.pages.length && Number.isFinite(pageRoles.distribution?.[role])
              ? numbers.format(pageRoles.distribution[role]) : "—"}</dd>
          </div>)}
        </dl>
        {pageRoles.duplicates.length ? <p className="text-muted-foreground">
          {copy.repeatedRoles} · {pageRoles.duplicates.map(role => copy.roles[role]).join(", ")}
        </p> : null}
        {pageRoles.pages.length ? <div className="max-h-56 overflow-auto rounded border">
          <table className="w-full text-left">
            <thead className="sticky top-0 bg-background">
              <tr>{[copy.source, copy.frameRole, copy.analyzedRole, copy.basis].map(label => (
                <th key={label} scope="col" className="border-b px-2 py-1.5">{label}</th>
              ))}</tr>
            </thead>
            <tbody>{pageRoles.pages.map(page => (
              <tr key={page.frameId} className="border-b last:border-b-0">
                <th scope="row" className="px-2 py-1.5 font-medium">{sourcePage(page.sourcePage)}</th>
                <td className="px-2 py-1.5">{t(frameRoleMessages[page.frameRole])}</td>
                <td className="px-2 py-1.5">{copy.roles[page.role]}</td>
                <td className="px-2 py-1.5">{page.basis === "title" ? copy.fromTitle : page.basis === "frame-role" ? copy.fromFrame : page.basis}</td>
              </tr>
            ))}</tbody>
          </table>
        </div> : empty}
      </AnalysisSection>

      {warnings.length ? <AnalysisSection title={`${copy.warnings} (${numbers.format(warnings.length)})`}>
        <ul className="list-disc space-y-1 pl-4 text-amber-800 dark:text-amber-300">
          {warnings.map(({ code, frameId, role }, index) => {
            const page = frameId === undefined ? undefined : pageByFrame.get(frameId);
            return <li key={index}>
              {[page === undefined ? null : sourcePage(page), role ? copy.roles[role] : null, warningText[code] ?? templateIssueText(code)].filter(Boolean).join(" · ")}
            </li>;
          })}
        </ul>
      </AnalysisSection> : null}

      <AnalysisSection title={copy.design}>
        <EvidenceList label={copy.palette} empty={copy.none} items={designSystem.palette.map(color => (
          <span className="inline-flex items-center gap-1.5">
            <span aria-hidden className="size-3 rounded-full border" style={{ backgroundColor: color }} />{color}
          </span>
        ))} />
        <EvidenceList label={copy.fonts} empty={copy.none} items={designSystem.fonts.map(({ family, weights }) =>
          [family, weights.join(", ")].filter(Boolean).join(" · ")
        )} />
        <EvidenceList label={copy.hierarchy} empty={copy.none} items={designSystem.textHierarchy.map(({ role, sizePt, count }) =>
          `${role} · ${numbers.format(sizePt)} pt × ${numbers.format(count)}`
        )} />
      </AnalysisSection>

      <AnalysisSection title={copy.fixed}>
        {fixedFrames.length ? <ul className="space-y-2">{fixedFrames.map(frame => (
          <li key={frame.frameId} className="space-y-1 rounded border p-2">
            <p className="font-medium">{sourcePage(frame.sourcePage)} · {t(frameRoleMessages[frame.frameRole])}</p>
            <p>{([
              [copy.elements, frame.elementCount],
              [copy.master, frame.masterCount],
              [copy.layout, frame.layoutCount],
              [copy.repeated, frame.repeatedCount],
            ] as const).map(([label, count]) => `${label} ${numbers.format(count)}`).join(" · ")}</p>
            {Object.keys(frame.kindCounts).length ? <p>{counts(frame.kindCounts).join(" · ")}</p> : null}
            {frame.fields.length ? <p>{copy.fields} · {frame.fields.join(", ")}</p> : null}
            <p>{copy.bodyRegion} · {([
              [t("reviewAxisX"), frame.bodyRegion.x],
              [t("reviewAxisY"), frame.bodyRegion.y],
              [t("reviewAxisWidth"), frame.bodyRegion.width],
              [t("reviewAxisHeight"), frame.bodyRegion.height],
            ] as const).map(([label, value]) => `${label} ${numbers.format(value)}`).join(" · ")}</p>
          </li>
        ))}</ul> : empty}
      </AnalysisSection>

      <AnalysisSection title={copy.body}>
        {bodyPatterns.length ? <ul className="space-y-2">{bodyPatterns.map(pattern => {
          const sourceTypes = counts(pattern.kindCounts);
          const bodyItems = counts(pattern.itemCounts);
          return <li key={pattern.frameId} className="space-y-1 rounded border p-2">
            <p className="font-medium">{sourcePage(pattern.sourcePage)} · {copy.bounds} {numbers.format(pattern.boundsCount)}</p>
            {sourceTypes.length ? <p>{copy.xmlKinds} · {sourceTypes.join(" · ")}</p> : null}
            {pattern.kinds.length ? <p>{pattern.kinds.join(", ")}</p> : null}
            {bodyItems.length ? <p>{copy.bodyItems} · {bodyItems.join(" · ")}</p> : null}
            {pattern.chartTypes.length ? <p>{copy.charts} · {pattern.chartTypes.join(", ")}</p> : null}
          </li>;
        })}</ul> : empty}
      </AnalysisSection>

      <AnalysisSection title={copy.components}>
        {components.length ? <ul className="space-y-2">{components.map((component, index) => (
          <li key={index} className="space-y-1 rounded border p-2">
            <p className="font-medium">{component.kind} × {numbers.format(component.count)}</p>
            <p className="break-words text-muted-foreground">{[
              component.basis === "component-style" ? copy.styleBasis : component.basis === "body" ? copy.bodyBasis : null,
              component.shape, component.fill, component.stroke,
              component.sourcePages.length
                ? component.sourcePages.map(sourcePage).join(", ")
                : component.pageCount === undefined ? null : `${copy.source} × ${numbers.format(component.pageCount)}`,
            ].filter(Boolean).join(" · ")}</p>
          </li>
        ))}</ul> : empty}
      </AnalysisSection>

      <AnalysisSection title={copy.references}>
        {references.length ? <ul className="space-y-2">{references.map(reference => {
          const source = reference.sourcePreviewKey ? previews?.[reference.sourcePreviewKey] : undefined;
          const frame = reference.framePreviewKey ? previews?.[reference.framePreviewKey] : undefined;
          return <li key={reference.frameId} className="space-y-2 rounded border p-2">
            <p className="font-medium">
              {sourcePage(reference.sourcePage)} · {reference.reviewStatus ? copy.statuses[reference.reviewStatus] : copy.noReview}
            </p>
            {source || frame ? <div className="grid gap-2 sm:grid-cols-2">
              {[[copy.sourcePreview, source], [copy.framePreview, frame]].map(([label, url]) => url ? (
                <figure key={label} className="space-y-1">
                  <figcaption>{label}</figcaption>
                  <img src={resolveBackendAssetUrl(url)} alt={`${sourcePage(reference.sourcePage)} · ${label}`} loading="lazy" className="max-h-36 w-full rounded border object-contain" />
                </figure>
              ) : null)}
            </div> : null}
          </li>;
        })}</ul> : empty}
      </AnalysisSection>
    </section>
  );
}
