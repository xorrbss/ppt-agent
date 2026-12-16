import { isRecord } from "@/lib/guards";
import { readFlaggedSlideEntries } from "../utils/flaggedSlides";

const categories = {
  textVisibility: ["텍스트 잘림·표시", "Text clipping and visibility"],
  textOverlap: ["텍스트 겹침", "Text overlap"],
  source: ["원본 내용", "Source content"],
  image: ["이미지", "Images"],
  table: ["표", "Tables"],
  chart: ["차트", "Charts"],
  page: ["페이지", "Pages"],
} as const;

type ReviewCategory = keyof typeof categories;
export type ReviewEvidence = ReadonlyMap<ReviewCategory, ReadonlySet<number | undefined>>;

const codes = new Map<string, ReviewCategory>(
  (Object.entries({
    textVisibility: ["text_clipped", "text_off_canvas", "text_hidden", "dom.clipping", "text_overflow", "text_container_overflow", "svg_common_header_title_overflow", "svg_common_header_text_hidden"],
    textOverlap: ["text_overlap", "svg_common_header_text_overlap", "timeline_caption_bar_ink_overlap"],
    source: ["source_visibility", "required_text_missing", "source_classification_unproven", "source_text_paint_occluded", "source_text_paint_unproven", "author:source_verbatim_fallback"],
    image: ["source_image_omitted", "svg_source_image_digest_mismatch", "svg_source_image_occurrence_mismatch"],
    table: ["native_requested_table_missing", "native_requested_table_not_editable", "svg_source_native_table_grid_mismatch", "svg_source_native_table_coverage_mismatch"],
    chart: ["native_requested_chart_missing", "native_requested_chart_not_editable", "native_requested_chart_unsupported", "source_native_chart_unprojectable", "server_chart_occluded", "svg_source_chart_label_mismatch", "svg_source_chart_numeric_mismatch"],
    page: ["author:placeholder", "svg_source_page_count_mismatch", "raster_generation_page_count_mismatch"],
  }) as [ReviewCategory, string[]][]).flatMap(([category, values]) =>
    values.map((value) => [value, category] as const),
  ),
);

function addEvidence(
  evidence: Map<ReviewCategory, Set<number | undefined>>,
  value: unknown,
  page?: number,
) {
  const code = isRecord(value) ? value.kind ?? value.code : value;
  if (typeof code !== "string") return;
  const category = codes.get(code) ?? (code.startsWith("svg:") ? codes.get(code.slice(4)) : undefined);
  if (!category) return;
  const pages = evidence.get(category) ?? new Set<number | undefined>();
  pages.add(page);
  evidence.set(category, pages);
}

function pageIndex(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

export function presentationReviewEvidence(presentation: unknown) {
  const evidence = new Map<ReviewCategory, Set<number | undefined>>();
  const pages = new Set<number>();
  const placeholderPages = new Set<number>();
  if (!isRecord(presentation) || !Array.isArray(presentation.slides)) return { evidence, pages: [], placeholderPages, sourcePreserved: false };
  const theme = presentation.theme;
  const sourcePreserved = isRecord(theme) && isRecord(theme.svg) && Boolean(theme.svg.sourcePreservation);
  const slides: unknown[] = presentation.slides;

  for (const flag of readFlaggedSlideEntries(presentation.theme)) {
    const placeholder = flag.remakeOutcome === "svg_failure_placeholder";
    if (!placeholder && flag.classification === "repair_not_admitted") continue;
    const matching = slides.flatMap((slide, index) => isRecord(slide) &&
      (flag.slideId ? slide.id === flag.slideId : slide.index === flag.index) ? [index] : []);
    const position = matching.length === 1 ? matching[0] : undefined;
    if (placeholder && position !== undefined) placeholderPages.add(position);
    if (position !== undefined) pages.add(position);
    (flag.reasons ?? [flag.reason]).forEach((reason) => addEvidence(evidence, reason, position));
  }
  slides.forEach((slide, position) => {
    if (!isRecord(slide) || !isRecord(slide.content) || !isRecord(slide.content.svgReceipt)) return;
    const { terminal, quality } = slide.content.svgReceipt;
    if (isRecord(terminal) && terminal.remakeOutcome === "svg_failure_placeholder") {
      placeholderPages.add(position);
      pages.add(position);
    }
    if (!isRecord(quality) || !Array.isArray(quality.failures) || quality.failures.length === 0) return;
    pages.add(position);
    quality.failures.forEach((failure) => addEvidence(evidence, failure, position));
  });
  return { evidence, pages: [...pages].sort((left, right) => left - right), placeholderPages, sourcePreserved };
}

export function operationReviewEvidence(result: Record<string, unknown>): ReviewEvidence {
  const evidence = new Map<ReviewCategory, Set<number | undefined>>();
  const addIssues = (issues: unknown, enclosingPage?: number) => {
    if (!Array.isArray(issues)) return;
    for (const issue of issues) {
      const index = isRecord(issue) ? issue.slide_index ?? issue.slideIndex : undefined;
      if (index !== undefined && (!pageIndex(index) || (enclosingPage !== undefined && index !== enclosingPage))) {
        addEvidence(evidence, issue);
        continue;
      }
      addEvidence(evidence, issue, pageIndex(index) ? index : enclosingPage);
    }
  };
  const slideResults = result.slide_results ?? result.slideResults;
  if (Array.isArray(slideResults)) {
    for (const slide of slideResults) {
      if (!isRecord(slide)) continue;
      const index = slide.slide_index ?? slide.slideIndex;
      addIssues(slide.remaining_issues, pageIndex(index) ? index : undefined);
    }
  }
  addIssues(result.remaining_issues);
  return evidence;
}

export function reviewEvidenceGroups(evidence: ReviewEvidence, locale: string) {
  return (Object.keys(categories) as ReviewCategory[]).flatMap((category) => {
    const pages = evidence.get(category);
    if (!pages?.size) return [];
    return [{
      category,
      label: categories[category][locale.startsWith("ko") ? 0 : 1],
      pages: [...pages].filter(pageIndex).sort((left, right) => left - right),
      hasUnattributed: pages.has(undefined),
    }];
  });
}
