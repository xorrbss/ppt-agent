"use client";

import React, {
  Suspense,
  useState,
  useEffect,
  useCallback,
  useRef,
} from "react";

import { DashboardApi } from "@/app/(presentation-generator)/services/api/dashboard";
import type { DashboardPresentation } from "@/app/(presentation-generator)/services/api/dashboard";
import { GenerationActivitySection } from "@/app/(presentation-generator)/(dashboard)/dashboard/components/GenerationActivitySection";
import { PresentationGrid } from "@/app/(presentation-generator)/(dashboard)/dashboard/components/PresentationGrid";
import { GenerationPageFrame } from "../../../generation-workspace/GenerationPageFrame";
import { UploadGalleryContext } from "../../../upload/components/UploadDesignGallery";
import UploadPage from "../../../upload/components/UploadPage";
import Link from "next/link";
import { useTranslations } from "next-intl";
import { ArrowUpDown, ChevronLeft, ChevronRight } from "lucide-react";

const PRESENTATIONS_PER_PAGE = 24;
const RECENT_WORK_ID = "dashboard-recent-work";

function DashboardRecentPresentations() {
  const t = useTranslations("dashboardHome");
  const [presentations, setPresentations] = useState<
    DashboardPresentation[] | null
  >(null);
  const [presentationTotal, setPresentationTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [searchQuery, setSearchQuery] = useState("");
  const [debouncedSearchQuery, setDebouncedSearchQuery] = useState("");
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [deckSortDirection, setDeckSortDirection] = useState<"desc" | "asc">(
    "desc"
  );
  const activeListRequest = useRef<AbortController | null>(null);
  const listRequestSequence = useRef(0);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setPage(1);
      setDebouncedSearchQuery(searchQuery.trim());
    }, 300);
    return () => window.clearTimeout(timer);
  }, [searchQuery]);

  const fetchPresentations = useCallback(async () => {
    activeListRequest.current?.abort();
    const controller = new AbortController();
    activeListRequest.current = controller;
    const requestSequence = ++listRequestSequence.current;
    try {
      setIsLoading(true);
      setError(null);
      const data = await DashboardApi.getPresentations(
        {
          q: debouncedSearchQuery || undefined,
          page,
          pageSize: PRESENTATIONS_PER_PAGE,
          sort: deckSortDirection,
          view: "dashboard",
        },
        controller.signal,
      );
      if (requestSequence !== listRequestSequence.current) return;
      setPresentations(data.items);
      setPresentationTotal(data.total);
    } catch {
      if (controller.signal.aborted) return;
      // A real fetch failure (500, timeout, backend unreachable) — NOT an empty
      // list. getPresentations() already returns [] for a genuine 404. Surface a
      // recoverable error so the grid shows its retry UI instead of the
      // "no presentations yet" empty state, which reads as account-wide data loss.
      setError(t("loadError"));
      setPresentationTotal(0);
    } finally {
      if (requestSequence === listRequestSequence.current) {
        setIsLoading(false);
        if (activeListRequest.current === controller) {
          activeListRequest.current = null;
        }
      }
    }
  }, [debouncedSearchQuery, deckSortDirection, page, t]);

  useEffect(() => {
    void fetchPresentations();
    return () => activeListRequest.current?.abort();
  }, [fetchPresentations]);

  const removePresentation = () => {
    if ((presentations?.length ?? 0) <= 1 && page > 1) {
      setPage((current) => Math.max(1, current - 1));
      return;
    }
    void fetchPresentations();
  };

  const totalPages = Math.max(
    1,
    Math.ceil(presentationTotal / PRESENTATIONS_PER_PAGE),
  );

  return (
    <div id={RECENT_WORK_ID} tabIndex={-1} className="devax-focus scroll-mt-24">
      <GenerationActivitySection />

      <section className="relative z-10 pt-2" aria-labelledby="dashboard-presentations-title">
        <div className="mb-4 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div className="flex items-baseline gap-2">
            <h2 id="dashboard-presentations-title" className="text-base font-semibold tracking-tight text-zinc-800">
              {t("presentations")}
            </h2>
            {!isLoading && (
              <span className="devax-status" aria-live="polite">
                {t("presentationCount", { count: presentationTotal })}
              </span>
            )}
          </div>
          <div className="devax-actions">
            <label className="block min-w-0 flex-1 sm:w-[280px]">
              <span className="sr-only">{t("searchLabel")}</span>
              <input
                type="search"
                value={searchQuery}
                onChange={(event) => setSearchQuery(event.target.value)}
                placeholder={t("searchPlaceholder")}
                data-testid="dashboard-presentation-search"
                className="devax-input"
              />
            </label>
            <button
              type="button"
              className="devax-btn devax-btn--icon"
              title={t("toggleSort")}
              aria-label={t("toggleSort")}
              onClick={() => {
                setPage(1);
                setDeckSortDirection((current) =>
                  current === "desc" ? "asc" : "desc"
                );
              }}
            >
              <ArrowUpDown
                className={`h-4 w-4 transition-transform duration-300 ${
                  deckSortDirection === "asc" ? "rotate-180" : ""
                }`}
              />
            </button>
          </div>
        </div>
        <PresentationGrid
          presentations={presentations ?? []}
          isLoading={isLoading}
          error={error}
          onPresentationDeleted={removePresentation}
          emptyTitle={
            debouncedSearchQuery ? t("noResults") : undefined
          }
          emptyDescription={
            debouncedSearchQuery
              ? t("tryAnotherSearch")
              : undefined
          }
        />
        {!isLoading && !error && presentationTotal > 0 && totalPages > 1 && (
          <nav
            className="mt-8 flex items-center justify-center gap-3"
            aria-label={t("pagination")}
          >
            <button
              type="button"
              onClick={() => setPage((current) => Math.max(1, current - 1))}
              disabled={page <= 1}
              aria-label={t("previousPage")}
              className="devax-btn devax-btn--sm devax-btn--icon"
            >
              <ChevronLeft className="h-4 w-4" />
            </button>
            <span className="min-w-[72px] text-center text-sm text-[#667085]">
              {page} / {totalPages}
            </span>
            <button
              type="button"
              onClick={() =>
                setPage((current) => Math.min(totalPages, current + 1))
              }
              disabled={page >= totalPages}
              aria-label={t("nextPage")}
              className="devax-btn devax-btn--sm devax-btn--icon"
            >
              <ChevronRight className="h-4 w-4" />
            </button>
          </nav>
        )}
      </section>
    </div>
  );
}

const DashboardPage: React.FC<{ publicV2CanaryEnabled?: boolean }> = ({
  publicV2CanaryEnabled = false,
}) => {
  const t = useTranslations("dashboardHome");
  const tWorkspace = useTranslations("slideWorkspace");

  return (
    <Suspense>
      <GenerationPageFrame header={null}>
        <UploadGalleryContext.Provider value={{
          recent: <DashboardRecentPresentations />,
          blankLabel: t("blank"),
          blankAriaLabel: t("createBlank"),
          creatingLabel: t("creating"),
          extraActions: publicV2CanaryEnabled && (
            <Link
              href="/public-v2"
              data-testid="public-v2-canary-cta"
              aria-label={t("publicV2Label")}
              className="devax-btn devax-btn--sm"
            >
              {t("publicV2")}
            </Link>
          ),
        }}>
          <UploadPage recentWork={{ id: RECENT_WORK_ID, label: tWorkspace("recent") }} />
        </UploadGalleryContext.Provider>
      </GenerationPageFrame>
    </Suspense>
  );
};

export default DashboardPage;
