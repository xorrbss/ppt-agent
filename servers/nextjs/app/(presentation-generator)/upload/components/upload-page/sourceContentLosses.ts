/**
 * What preserving original content would cost this particular deck.
 *
 * Only confirmed raster fallbacks need consent. The server validates native
 * charts and tables during admission and rejects unsupported content.
 *
 * Kept free of runtime imports (the summary arrives as a type) so it can be
 * exercised on its own.
 */

import type { SourceContentAnalysisSummary } from "../../../services/api/source-content/contract";

/** The losses, phrased for the user. Empty means nothing is left behind. */
export const sourceContentLosses = (
  summary: SourceContentAnalysisSummary,
): string[] => {
  const losses: string[] = [];
  if (summary.rasterFallbackBlocks > 0) {
    losses.push(
      `다시 구성할 수 없는 ${summary.rasterFallbackBlocks}개 블록은 편집할 수 없는 이미지로 보관됩니다.`,
    );
  }
  return losses;
};
