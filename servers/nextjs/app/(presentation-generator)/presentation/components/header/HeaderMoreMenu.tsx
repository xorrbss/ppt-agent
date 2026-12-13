"use client";

import { Ellipsis, FilePlus2, RotateCcw, ScanSearch } from "lucide-react";
import Link from "next/link";
import { useLocale, useTranslations } from "next-intl";
import { useState } from "react";

import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";

import AuthoredPageRemake from "../AuthoredPageRemake";
import VersionHistoryPopover from "../VersionHistoryPopover";
import { getSlideManagementCopy } from "../slideManagementCopy";
import type {
  WorkspaceCommandDispatcher,
  WorkspacePageRemakeRequester,
  WorkspaceQualityReviewRequester,
} from "../../workspace";

const menuButtonClass =
  "devax-btn devax-btn--ghost devax-btn--sm w-full !justify-start";

interface HeaderMoreMenuProps {
  presentationId: string;
  isSvgDeck?: boolean;
  canRemakePage?: boolean;
  currentSlide?: number;
  isStreaming: boolean | null;
  isPresentationSaving: boolean;
  mutationsEnabled: boolean;
  historyEnabled: boolean;
  workspaceCommandsEnabled: boolean;
  onWorkspaceCommand?: WorkspaceCommandDispatcher;
  onWorkspaceQualityReviewRequest?: WorkspaceQualityReviewRequester;
  onWorkspacePageRemakeRequest?: WorkspacePageRemakeRequester;
  onQualityReview: () => void;
  onRegenerate: () => void;
}

const HeaderMoreMenu = ({
  presentationId,
  isSvgDeck = false,
  canRemakePage = false,
  currentSlide,
  isStreaming,
  isPresentationSaving,
  mutationsEnabled,
  historyEnabled,
  workspaceCommandsEnabled,
  onWorkspaceCommand,
  onWorkspaceQualityReviewRequest,
  onWorkspacePageRemakeRequest,
  onQualityReview,
  onRegenerate,
}: HeaderMoreMenuProps) => {
  const t = useTranslations("presentationHeader");
  const copy = getSlideManagementCopy(useLocale());
  const [open, setOpen] = useState(false);
  const closeThen = (action: () => void) => {
    setOpen(false);
    action();
  };

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <button
          type="button"
          className="devax-btn devax-btn--ghost devax-btn--sm devax-btn--icon shrink-0"
          data-testid="presentation-more-trigger"
          aria-label={t("moreAria")}
          title={t("more")}
        >
          <Ellipsis className="h-4 w-4" aria-hidden="true" />
        </button>
      </PopoverTrigger>
      <PopoverContent
        align="end"
        aria-label={t("actions")}
        className="devax-panel max-h-[min(640px,calc(100dvh-5rem))] w-[min(26rem,calc(100vw-2rem))] overflow-y-auto p-3"
      >
        <div className="space-y-1">
          <Link href="/upload" className={menuButtonClass} onClick={() => setOpen(false)}>
            <FilePlus2 className="size-4" aria-hidden="true" />
            {copy.newPresentation}
          </Link>
          {canRemakePage ? (
            <div
              className="[&>button]:h-9 [&>button]:w-full [&>button]:justify-start [&>button]:rounded-lg [&>button]:border-0 [&>button]:px-3 [&>button]:text-sm [&>button]:font-medium [&>button]:shadow-none"
            >
              <AuthoredPageRemake
                currentSlide={currentSlide}
                disabled={
                  !workspaceCommandsEnabled ||
                  !onWorkspaceCommand ||
                  isStreaming === true ||
                  isPresentationSaving
                }
                workspaceCommandsEnabled={workspaceCommandsEnabled}
                onWorkspacePageRemakeRequest={onWorkspacePageRemakeRequest}
              />
            </div>
          ) : null}
          {isSvgDeck ? (
            <button
              type="button"
              className={menuButtonClass}
              disabled={
                !workspaceCommandsEnabled ||
                !onWorkspaceQualityReviewRequest ||
                isStreaming === true
              }
              onClick={() => closeThen(onQualityReview)}
              data-testid="workspace-quality-review"
              aria-label={t("qualityReviewAria")}
            >
              <ScanSearch className="h-4 w-4" aria-hidden="true" />
              {t("qualityReview")}
            </button>
          ) : null}
          {mutationsEnabled ? (
            <button
              type="button"
              className={menuButtonClass}
              onClick={() => closeThen(onRegenerate)}
              data-testid="presentation-regenerate"
              aria-label={t("regenerate")}
            >
              <RotateCcw className="h-4 w-4" aria-hidden="true" />
              {t("regenerate")}
            </button>
          ) : null}
          <VersionHistoryPopover
            presentationId={presentationId}
            disabled={isStreaming === true}
            allowRestore={historyEnabled}
            workspaceCommandsEnabled={workspaceCommandsEnabled}
            onWorkspaceCommand={onWorkspaceCommand}
            triggerLabel={t("versionHistory")}
          />
        </div>
      </PopoverContent>
    </Popover>
  );
};

export default HeaderMoreMenu;
