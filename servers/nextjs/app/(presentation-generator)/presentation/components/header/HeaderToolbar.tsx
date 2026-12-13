"use client";
import { Play, Redo2, Undo2 } from "lucide-react";
import { useTranslations } from "next-intl";

import ToolTip from "@/components/ToolTip";
import type { PresentationData } from "@/store/slices/presentationGeneration";

const HeaderToolbar = ({
  presentationData,
  isStreaming,
  historyEnabled,
  canUndo,
  canRedo,
  onUndo,
  onRedo,
  handleStartPresentation,
}: {
  presentationData: PresentationData | null;
  isStreaming: boolean | null;
  historyEnabled: boolean;
  canUndo: boolean;
  canRedo: boolean;
  onUndo: () => void;
  onRedo: () => void;
  handleStartPresentation: () => void;
}) => {
  const t = useTranslations("presentationHeader");
  const iconButton = "devax-btn devax-btn--ghost devax-btn--sm devax-btn--icon";

  return (
  <div className="devax-actions shrink-0 !flex-nowrap !gap-0.5">
    {historyEnabled && (
      <>
        <ToolTip content={t("undo")}>
          <button
            type="button"
            disabled={!canUndo}
            data-testid="presentation-undo"
            aria-label={t("undo")}
            className={iconButton}
            onClick={onUndo}
          >
            <Undo2 className="size-4" aria-hidden="true" />
          </button>
        </ToolTip>
        <ToolTip content={t("redo")}>
          <button
            type="button"
            disabled={!canRedo}
            data-testid="presentation-redo"
            aria-label={t("redo")}
            className={iconButton}
            onClick={onRedo}
          >
            <Redo2 className="size-4" aria-hidden="true" />
          </button>
        </ToolTip>
      </>
    )}
    <ToolTip content={t("startPresentation")}>
      <button
        type="button"
        onClick={handleStartPresentation}
        disabled={
          isStreaming ||
          !presentationData?.slides ||
          presentationData?.slides.length === 0
        }
        aria-label={t("startPresentation")}
        className={iconButton}
      >
        <Play className="size-4" aria-hidden="true" />
      </button>
    </ToolTip>
  </div>
  );
};

export default HeaderToolbar;
