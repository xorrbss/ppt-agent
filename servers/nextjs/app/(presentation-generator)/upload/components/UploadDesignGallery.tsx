"use client";

import React, { createContext, useContext, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useTranslations } from "next-intl";
import { Loader2, Plus } from "lucide-react";

import { notify } from "@/components/ui/sonner";
import { DashboardApi, type PresentationResponse } from "../../services/api/dashboard";
import { PresentationGenerationApi } from "../../services/api/presentation-generation";
import { PresentationGrid } from "../../(dashboard)/dashboard/components/PresentationGrid";

export const UploadGalleryContext = createContext<{
  recent: React.ReactNode;
  blankLabel: string;
  blankAriaLabel: string;
  creatingLabel: string;
  extraActions: React.ReactNode;
} | null>(null);

function RecentPresentations() {
  const t = useTranslations("slideWorkspace");
  const [presentations, setPresentations] = useState<PresentationResponse[]>([]);
  const [status, setStatus] = useState<"loading" | "ready" | "error">("loading");
  const [requestVersion, setRequestVersion] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    setStatus("loading");
    DashboardApi.getPresentations({ page: 1, pageSize: 8, sort: "desc" }, controller.signal)
      .then((result) => {
        if (controller.signal.aborted) return;
        setPresentations(result.items);
        setStatus("ready");
      })
      .catch(() => {
        if (!controller.signal.aborted) setStatus("error");
      });
    return () => controller.abort();
  }, [requestVersion]);

  if (status === "error") {
    return (
      <div className="rounded-xl border border-[#EBEBEC] p-8 text-center" role="alert">
        <p className="text-sm text-[#6B6B73]">{t("recentError")}</p>
        <button className="devax-btn devax-btn--sm mt-3" onClick={() => setRequestVersion((value) => value + 1)} type="button">
          {t("retry")}
        </button>
      </div>
    );
  }

  return (
    <div className="devax-recent-gallery" aria-busy={status === "loading"}>
      <PresentationGrid
        presentations={presentations}
        isLoading={status === "loading"}
        onPresentationDeleted={() => setRequestVersion((value) => value + 1)}
        emptyTitle={t("recentEmpty")}
        emptyDescription={t("recentEmptyDescription")}
      />
      <Link href="/dashboard" className="mt-5 inline-flex text-sm font-medium text-slate-600 underline-offset-4 hover:text-violet-700 hover:underline">
        {t("allPresentations")}
      </Link>
    </div>
  );
}

interface UploadDesignGalleryProps {
  children: React.ReactNode;
  expanded?: boolean;
  onDone?: () => void;
}

export default function UploadDesignGallery({
  children,
  expanded = true,
  onDone,
}: UploadDesignGalleryProps) {
  const t = useTranslations("slideWorkspace");
  const tUpload = useTranslations("upload");
  const router = useRouter();
  const gallery = useContext(UploadGalleryContext);
  const [creating, setCreating] = useState(false);
  const createInFlight = useRef(false);

  const createBlank = async () => {
    if (createInFlight.current) return;
    createInFlight.current = true;
    setCreating(true);
    try {
      const presentation = await PresentationGenerationApi.createBlankPresentation();
      router.push(`/presentation?id=${encodeURIComponent(presentation.id)}&driver=standard`);
    } catch {
      notify.error(t("createError"));
    } finally {
      createInFlight.current = false;
      setCreating(false);
    }
  };

  return (
    <div className="mx-auto mt-6 max-w-[1080px]">
      <div
        id="authored-style-catalog"
        role="region"
        aria-label={tUpload("simplifyStyleLabel")}
        tabIndex={-1}
        hidden={!expanded}
        className="mb-6 min-w-0 scroll-mt-20 space-y-4"
        data-testid="upload-design-gallery-content"
      >
        {children}
        {onDone && (
          <div className="devax-actions sticky bottom-2 z-10 justify-end">
            <button type="button" className="devax-btn devax-btn--primary" onClick={onDone}>
              {tUpload("simplifyStyleDone")}
            </button>
          </div>
        )}
      </div>
      <div className="devax-actions mb-3 justify-end">
        <button
          type="button"
          disabled={creating}
          aria-busy={creating}
          aria-label={gallery?.blankAriaLabel}
          onClick={() => void createBlank()}
          className="devax-btn devax-btn--sm"
        >
          {creating ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" /> : <Plus className="h-4 w-4" aria-hidden="true" />}
          {gallery ? (creating ? gallery.creatingLabel : gallery.blankLabel) : t("newSlide")}
        </button>
        {gallery?.extraActions}
      </div>
      {gallery ? gallery.recent : (
        <section>
          <h2 className="mb-3 text-base font-semibold">{t("recent")}</h2>
          <RecentPresentations />
        </section>
      )}
    </div>
  );
}
