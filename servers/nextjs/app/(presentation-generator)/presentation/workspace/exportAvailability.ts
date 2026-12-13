import { useLocale, useTranslations } from "next-intl";

function sourcePreservingSvgPdfUnavailable(presentation: unknown): boolean {
  const deck = presentation as {
    theme?: { svg?: { sourcePreservation?: unknown } };
    slides?: Array<{ content?: { svgReceipt?: { source_preservation?: unknown } } }>;
  } | null | undefined;
  return deck?.theme?.svg?.sourcePreservation != null ||
    (Array.isArray(deck?.slides) && deck.slides.some((slide) => slide?.content?.svgReceipt?.source_preservation != null));
}

export type ExportFormat = "pdf" | "pptx";

export function exportUnavailableReason(
  presentation: unknown, format: ExportFormat, legacyPdfUnavailable = false,
): string | undefined {
  const projection = (presentation as { export_unavailable?: Partial<Record<ExportFormat, unknown>> } | null)?.export_unavailable;
  if (projection && typeof projection === "object" && !Array.isArray(projection)) {
    const reason = projection[format];
    return typeof reason === "string" && reason ? reason : undefined;
  }
  if (format === "pdf" && (legacyPdfUnavailable || sourcePreservingSvgPdfUnavailable(presentation))) {
    return "svg_source_export_format_unsupported";
  }
}

export function useExportUnavailable(presentation: unknown, legacyPdfUnavailable = false) {
  const backend = useTranslations("backend");
  const ko = useLocale().startsWith("ko");
  const pptx = exportUnavailableReason(presentation, "pptx");
  const pdf = exportUnavailableReason(presentation, "pdf", legacyPdfUnavailable);
  const describe = (reason?: string) => {
    switch (reason) {
      case undefined:
        return undefined;
      case "svg_source_export_format_unsupported":
        if (!pptx) return backend("error_svg_source_export_format_unsupported");
        return ko ? "원본을 보존하는 문서는 PDF로 내보낼 수 없습니다." : "Source-preserving presentations cannot be exported as PDF.";
      case "svg_template_font_export_unsupported":
        return ko ? "원본 보존과 등록 템플릿을 함께 적용한 문서는 PPTX로 내보낼 수 없습니다."
          : "PPTX export is unavailable when source preservation and a registered template are used together.";
      case "svg_template_font_manifest_missing":
        return ko ? "등록된 템플릿의 글꼴 정보가 없어 내보낼 수 없습니다." : "The registered template is missing font information.";
      default:
        return ko ? "이 문서는 현재 이 형식으로 내보낼 수 없습니다." : "This document cannot currently be exported in this format.";
    }
  };
  return { pptx: describe(pptx), pdf: describe(pdf) };
}
