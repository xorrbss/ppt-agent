"use client";
import React, { useMemo } from "react";
import { AlertTriangle } from "lucide-react";
import { useTranslations } from "next-intl";

import { Button } from "@/components/ui/button";
import { ReviewEvidenceSummary } from "../workspace/QualityReviewRemainingIssues";
import { presentationReviewEvidence } from "../workspace/reviewEvidence";

interface ReviewRequiredBannerProps {
  /** 0-based positions of the slides that need review. */
  pages: readonly number[];
  /** Published page receipts and stable slide identities. */
  presentation?: unknown;
  selectedSlide: number;
  onSelectPage: (position: number) => void;
  onRemake?: (position: number) => void;
  /** Opens the existing quality-review flow scoped to the flagged pages. */
  onReview?: () => void;
}

/**
 * Shown above the slides when a deck was published with pages that need
 * review: the deck is usable, and this lists exactly which pages to look at.
 */
export function ReviewRequiredBanner({
  pages,
  presentation,
  selectedSlide,
  onSelectPage,
  onRemake,
  onReview,
}: ReviewRequiredBannerProps) {
  const t = useTranslations("pageQualityReview");
  const review = useMemo(() => presentationReviewEvidence(presentation), [presentation]);
  const reviewPages = presentation === undefined ? pages : review.pages;
  if (reviewPages.length === 0 && review.evidence.size === 0) return null;
  return (
    <div
      role="status"
      data-testid="review-required-banner"
      className="flex shrink-0 flex-wrap items-center gap-x-3 gap-y-2 border-y border-amber-200 bg-amber-50 px-6 py-2 text-xs text-amber-900"
    >
      {reviewPages.length > 0 && <span className="inline-flex items-center gap-1.5 font-semibold">
        <AlertTriangle aria-hidden="true" className="h-3.5 w-3.5" />
        {review.placeholderPages.size > 0
          ? t(review.sourcePreserved ? "banner.sourcePlaceholderWarning" : "banner.placeholderWarning", { count: review.placeholderPages.size })
          : t("banner.title", { count: reviewPages.length })}
      </span>}
      {review.placeholderPages.size > 0 && reviewPages.length > review.placeholderPages.size && (
        <span>{t("banner.title", { count: reviewPages.length })}</span>
      )}
      <ul aria-label={t("banner.pagesLabel")} className="flex min-w-0 flex-wrap gap-1.5">
        {reviewPages.map((position) => (
          <li key={position}>
            <button
              type="button"
              data-testid="review-required-page-chip"
              aria-label={review.placeholderPages.has(position)
                ? undefined
                : t("banner.pageChipAria", { page: position + 1 })}
              aria-current={position === selectedSlide ? "true" : undefined}
              onClick={() => onSelectPage(position)}
              className={`rounded-full border px-2 py-0.5 font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-amber-400 ${
                position === selectedSlide
                  ? "border-amber-500 bg-amber-200"
                  : "border-amber-300 bg-white hover:bg-amber-100"
              }`}
            >
              {review.placeholderPages.has(position)
                ? t("banner.failedPage", { page: position + 1 })
                : t("banner.pageChip", { page: position + 1 })}
            </button>
            {review.placeholderPages.has(position) && !review.sourcePreserved && onRemake && (
              <button
                type="button"
                className="ml-1 font-semibold underline underline-offset-2"
                onClick={() => onRemake(position)}
              >
                {t("banner.remakePage", { page: position + 1 })}
              </button>
            )}
          </li>
        ))}
      </ul>
      {onReview && reviewPages.length > 0 && (
        <Button
          type="button"
          size="sm"
          variant="outline"
          data-testid="review-required-start"
          onClick={onReview}
          className="ml-auto h-7 border-amber-300 bg-white text-xs text-amber-900 hover:bg-amber-100"
        >
          {t("banner.review")}
        </Button>
      )}
      {presentation !== undefined && <div className="basis-full"><ReviewEvidenceSummary evidence={review.evidence} /></div>}
    </div>
  );
}

export default ReviewRequiredBanner;
