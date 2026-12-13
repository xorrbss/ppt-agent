import type { SvgTemplateRegistrationAnalysis as Analysis } from "../../services/api/svg-templates";

export function svgTemplateReadiness(analysis: Analysis, previews?: Record<string, string>) {
  const frames = analysis.fixedFrames;
  const references = new Map(analysis.references.map(ref => [ref.frameId, ref]));
  const review = { approved: 0, blocked: 0, "review-required": 0, unknown: 0 };
  const issues = {
    blocked: new Set<number>(),
    missingSource: new Set<number>(),
    missingFrame: new Set<number>(),
    compare: new Set<number>(),
    noRecord: new Set<number>(),
    warnings: new Set<number>(),
  };
  const source = { available: 0, measured: 0 };
  const frame = { available: 0, measured: 0 };
  const warned = new Set(analysis.warnings.map(item => item.frameId));
  for (const { frameId, sourcePage } of frames) {
    const ref = references.get(frameId);
    const match = ref?.sourcePage === sourcePage ? ref : undefined;
    const status = match?.reviewStatus;
    if (status === "approved" || status === "blocked" || status === "review-required") {
      review[status]++;
      if (status === "blocked") issues.blocked.add(sourcePage);
      if (status === "review-required") issues.compare.add(sourcePage);
    } else {
      review.unknown++;
      issues.noRecord.add(sourcePage);
    }
    if (warned.has(frameId)) issues.warnings.add(sourcePage);
    if (!match || !previews) continue;
    for (const [key, metric, missing] of [
      [match.sourcePreviewKey, source, issues.missingSource],
      [match.framePreviewKey, frame, issues.missingFrame],
    ] as const) {
      metric.measured++;
      if (key && typeof previews[key] === "string" && previews[key].trim()) metric.available++;
      else missing.add(sourcePage);
    }
  }
  return { total: frames.length, review, source, frame, issues };
}
