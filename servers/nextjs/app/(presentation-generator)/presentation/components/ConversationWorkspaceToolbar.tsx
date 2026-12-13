"use client";

import { Minus, PanelLeft, Plus } from "lucide-react";
import { useLayoutEffect } from "react";
import { useLocale, useTranslations } from "next-intl";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle, SheetTrigger } from "@/components/ui/sheet";
import { SLIDE_ZOOM } from "../hooks/useConversationWorkspaceLayout";
import type { SlideManagement } from "../hooks/useSlideManagement";
import { getSlideManagementCopy } from "./slideManagementCopy";
import { StoredTemplateSlideLifecycle } from "./StoredTemplateSlideLifecycle";
import SidePanel from "./SidePanel";

export function ConversationWorkspaceToolbar({
  split, activePane, onPaneChange, chatCollapsed, onToggleChat,
  showThumbnails, thumbnailsOpen, onThumbnailsOpenChange,
  selectedSlide, onSlideClick, presentationId, loading, lifecycleEnabled = false,
  slideManagement, slideZoom = SLIDE_ZOOM.fit, onSlideZoomChange,
}: {
  split: boolean;
  activePane: "slides" | "chat";
  onPaneChange: (pane: "slides" | "chat") => void;
  chatCollapsed: boolean;
  onToggleChat: () => void;
  showThumbnails: boolean;
  thumbnailsOpen: boolean;
  onThumbnailsOpenChange: (open: boolean) => void;
  selectedSlide: number;
  onSlideClick: (index: number) => void;
  presentationId: string;
  loading: boolean;
  lifecycleEnabled?: boolean;
  slideManagement?: SlideManagement;
  slideZoom?: number;
  onSlideZoomChange?: (zoom: number) => void;
}) {
  const t = useTranslations("presentationWorkspaceToolbar");
  const copy = getSlideManagementCopy(useLocale());
  const slidesVisible = split || activePane === "slides";
  const zoomGroup = "devax-btn devax-btn--ghost devax-btn--sm";

  useLayoutEffect(() => {
    if (showThumbnails && thumbnailsOpen) {
      onThumbnailsOpenChange(false);
      document.querySelector<HTMLElement>(
        `[data-thumbnail-display="rail"] [data-testid="slide-thumbnail-select-${selectedSlide}"]`,
      )?.focus({ preventScroll: true });
    }
  }, [onThumbnailsOpenChange, selectedSlide, showThumbnails, thumbnailsOpen]);

  return (
    <div className="devax-actions shrink-0 border-b border-neutral-200 bg-white px-3 py-2">
      {!split && (
        <div className="devax-actions min-w-0 flex-1 !flex-nowrap !gap-1" role="tablist" aria-label={t("workspace")}>
          {(["slides", "chat"] as const).map((pane) => (
            <button key={pane} type="button" id={`compact-${pane}-tab`} role="tab"
              aria-selected={activePane === pane}
              aria-controls={pane === "slides" ? "presentation-slides-pane" : "workspace-chat-pane"}
              data-testid={`responsive-${pane}-tab`}
              onClick={() => onPaneChange(pane)}
              onKeyDown={(event) => {
                if (
                  event.key !== "ArrowLeft" &&
                  event.key !== "ArrowRight" &&
                  event.key !== "Home" &&
                  event.key !== "End"
                ) {
                  return;
                }
                event.preventDefault();
                event.stopPropagation();
                const next =
                  event.key === "Home"
                    ? "slides"
                    : event.key === "End"
                      ? "chat"
                      : pane === "slides"
                        ? "chat"
                        : "slides";
                onPaneChange(next);
                document.getElementById(`compact-${next}-tab`)?.focus();
              }}
              tabIndex={activePane === pane ? 0 : -1}
              className={`devax-btn devax-btn--sm min-w-0 flex-1 ${activePane === pane ? "devax-btn--primary" : "devax-btn--ghost"}`}>
              {pane === "slides" ? t("slides") : t("chat")}
            </button>
          ))}
        </div>
      )}
      {!showThumbnails && (
        <Sheet open={thumbnailsOpen} onOpenChange={onThumbnailsOpenChange}>
          <SheetTrigger asChild>
            <button type="button" data-testid="mobile-thumbnail-drawer-trigger"
              aria-label={thumbnailsOpen ? t("closeSlideList") : t("openSlideList")}
              className="devax-btn devax-btn--ghost devax-btn--sm shrink-0 !whitespace-nowrap">
              <PanelLeft className="h-4 w-4" aria-hidden="true" />{t("slideList")}
            </button>
          </SheetTrigger>
          <SheetContent side="left" data-testid="mobile-thumbnail-drawer"
            className="devax-panel flex h-dvh w-[min(320px,calc(100vw-16px))] max-w-none flex-col gap-3 p-4 [&>button]:h-11 [&>button]:w-11">
            <SheetHeader className="pr-12 text-left">
              <SheetTitle>{t("slideList")}</SheetTitle>
              <SheetDescription>{t("selectSlide")}</SheetDescription>
            </SheetHeader>
            {slideManagement && <StoredTemplateSlideLifecycle management={slideManagement} />}
            <div className="min-h-0 flex-1 overflow-hidden pt-2">
              <SidePanel selectedSlide={selectedSlide} onSlideClick={onSlideClick}
                presentationId={presentationId} loading={loading} mutationsEnabled={false}
                lifecycleEnabled={lifecycleEnabled} displayMode="drawer" slideManagement={slideManagement} />
            </div>
          </SheetContent>
        </Sheet>
      )}
      {slidesVisible && onSlideZoomChange && (
        <div className="devax-actions !flex-nowrap !gap-0" role="group" aria-label={copy.zoom}
          onKeyDown={event => {
            if (event.ctrlKey || event.metaKey || event.altKey) return;
            const next = event.key === "+" || event.key === "=" ? slideZoom + SLIDE_ZOOM.step
              : event.key === "-" ? slideZoom - SLIDE_ZOOM.step : event.key === "0" ? SLIDE_ZOOM.fit : null;
            if (next === null) return;
            event.preventDefault();
            event.stopPropagation();
            onSlideZoomChange(next);
          }}>
          <button type="button" aria-label={copy.zoomOut} title={copy.zoomOut}
            className={`${zoomGroup} devax-btn--icon`} disabled={slideZoom <= SLIDE_ZOOM.min}
            onClick={() => onSlideZoomChange(slideZoom - SLIDE_ZOOM.step)}>
            <Minus className="size-4" aria-hidden="true" />
          </button>
          <button type="button" className={`${zoomGroup} tabular-nums`} title={copy.zoomReset}
            aria-label={`${copy.zoomReset} (${slideZoom}%)`} onClick={() => onSlideZoomChange(SLIDE_ZOOM.fit)}>
            {slideZoom}%
          </button>
          <button type="button" aria-label={copy.zoomIn} title={copy.zoomIn}
            className={`${zoomGroup} devax-btn--icon`} disabled={slideZoom >= SLIDE_ZOOM.max}
            onClick={() => onSlideZoomChange(slideZoom + SLIDE_ZOOM.step)}>
            <Plus className="size-4" aria-hidden="true" />
          </button>
        </div>
      )}
      {slideManagement && (showThumbnails || !thumbnailsOpen) && (
        <StoredTemplateSlideLifecycle management={slideManagement} />
      )}
      {split && (
        <button type="button" aria-expanded={!chatCollapsed} aria-controls="workspace-chat-pane"
          data-testid="workspace-drawer-toggle" onClick={onToggleChat}
          className="devax-btn devax-btn--ghost devax-btn--sm ml-auto">
          {chatCollapsed ? t("openChat") : t("collapseChat")}
        </button>
      )}
    </div>
  );
}
