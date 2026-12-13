"use client";

import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { useTranslations } from "next-intl";
import { CheckSquare, Ellipsis, Plus } from "lucide-react";
import { useSelector } from "react-redux";
import {
  DndContext, closestCenter, KeyboardSensor, PointerSensor, useSensor, useSensors,
} from "@dnd-kit/core";
import { SortableContext, sortableKeyboardCoordinates, verticalListSortingStrategy } from "@dnd-kit/sortable";
import type { RootState } from "@/store/store";
import { Popover, PopoverAnchor, PopoverContent } from "@/components/ui/popover";
import { SortableSlide } from "./SortableSlide";
import { SlideThumbnailCard } from "./SlideThumbnailCard";
import { StoredTemplateSlideLifecycle } from "./StoredTemplateSlideLifecycle";
import { useSlideManagement, type SlideManagement } from "../hooks/useSlideManagement";
import { getThumbnailScrollTarget } from "../utils/slideScrollSync";
import { flaggedSlideKey } from "../utils/flaggedSlides";
import type { Slide } from "../../types/slide";

interface SidePanelProps {
  selectedSlide: number;
  onSlideClick: (index: number) => void;
  presentationId: string;
  loading: boolean;
  mutationsEnabled?: boolean;
  lifecycleEnabled?: boolean;
  displayMode?: "rail" | "drawer";
  slideManagement?: SlideManagement;
}

function StandaloneSidePanel(props: SidePanelProps) {
  const slideManagement = useSlideManagement({
    ...props,
    mutationsEnabled: props.mutationsEnabled ?? true,
    lifecycleEnabled: props.lifecycleEnabled ?? false,
  });
  return <SidePanelContents {...props} slideManagement={slideManagement} showStatus />;
}

function SidePanelContents({
  selectedSlide, presentationId, loading, displayMode = "rail", slideManagement, showStatus,
}: SidePanelProps & { slideManagement: SlideManagement; showStatus?: boolean }) {
  const t = useTranslations("slideNavigation");
  const { presentationData, flaggedSlides } = useSelector((state: RootState) => state.presentationGeneration);
  const slides: Slide[] | undefined = presentationData?.id === presentationId && Array.isArray(presentationData.slides)
    ? presentationData.slides : undefined;
  const thumbnailScrollRef = useRef<HTMLDivElement>(null);
  const menuAnchor = useRef<HTMLElement | null>(null);
  const [menuSlideId, setMenuSlideId] = useState<string | null>(null);
  const [multiSelect, setMultiSelect] = useState(false);
  const { copy, selectedIds, canReorder, showActions, actionTarget } = slideManagement;
  const activeMenuIndex = slides?.findIndex(slide => slide.id === menuSlideId) ?? -1;
  const previewScale = displayMode === "drawer" ? 0.18 : undefined;
  const sensors = useSensors(
    useSensor(PointerSensor, { activationConstraint: { distance: 8 } }),
    useSensor(KeyboardSensor, { coordinateGetter: sortableKeyboardCoordinates }),
  );

  const thumbnail = (index: number) => thumbnailScrollRef.current?.querySelector<HTMLElement>(
    `[data-testid="slide-thumbnail-select-${index}"]`,
  );

  useEffect(() => {
    const container = thumbnailScrollRef.current;
    const selected = container?.querySelector<HTMLElement>(`[data-slide-thumbnail-index="${selectedSlide}"]`);
    if (!container || !selected) return;
    const containerRect = container.getBoundingClientRect();
    const thumbnailRect = selected.getBoundingClientRect();
    const targetTop = thumbnailRect.top - containerRect.top + container.scrollTop;
    const target = getThumbnailScrollTarget({
      scrollTop: container.scrollTop,
      clientHeight: container.clientHeight,
      targetTop,
      targetBottom: targetTop + thumbnailRect.height,
    });
    if (target !== null) container.scrollTo({ top: target, behavior: "smooth" });
  }, [selectedSlide, slides?.length]);

  function openMenu(id: string, anchor: HTMLElement) {
    menuAnchor.current = anchor;
    setMenuSlideId(id);
  }

  function handleThumbnailKey(event: KeyboardEvent<HTMLDivElement>, index: number, id: string | null) {
    if (!slides || event.defaultPrevented || event.nativeEvent.isComposing ||
      !(event.target instanceof HTMLElement) || !event.target.matches('[data-testid^="slide-thumbnail-select-"]')) return;
    const modified = event.ctrlKey || event.metaKey;
    const key = event.key.toLowerCase();
    const step = key === "arrowup" ? -1 : key === "arrowdown" ? 1 : 0;
    if (id && showActions && (key === "contextmenu" || (event.shiftKey && key === "f10"))) {
      openMenu(id, event.target);
    } else if (id && event.altKey && step && slideManagement.canMove(id, step)) {
      slideManagement.move(id, step);
    } else if (!event.altKey && !modified && step) {
      const next = Math.min(Math.max(index + step, 0), slides.length - 1);
      slideManagement.selectSlide(next, event.shiftKey ? "range" : "single", displayMode === "rail");
      thumbnail(next)?.focus();
    } else if (modified && key === "a" && slideManagement.selectionAvailable && !event.altKey) {
      slideManagement.selectAll();
    } else if (key === "escape" && selectedIds.length > 1) {
      slideManagement.clearSelection();
    } else {
      const action = modified && key === "m" ? "add" : modified && key === "d" ? "duplicate"
        : !modified && key === "delete" ? "delete" : null;
      if (!action || !id || event.altKey || event.shiftKey || slideManagement.actionReason(action, id)) return;
      if (!event.repeat) slideManagement.runAction(action, id);
    }
    event.preventDefault();
    event.stopPropagation();
  }

  if (loading || !slides?.length) return null;
  const addReason = slideManagement.actionReason("add");
  const canSelectMultiple = slideManagement.selectionAvailable && slides.length > 1;

  return (
    <div data-thumbnail-display={displayMode} className="devax-panel flex h-full w-full min-w-0 flex-col gap-1 p-1.5">
      {showStatus && <StoredTemplateSlideLifecycle management={slideManagement} />}
      {canSelectMultiple && (
        <div className="devax-actions justify-center">
          <button type="button" className={`devax-btn devax-btn--sm ${multiSelect ? "devax-btn--primary" : "devax-btn--ghost"}`}
            aria-pressed={multiSelect} title={copy.multiSelect}
            onClick={() => {
              if (multiSelect) slideManagement.clearSelection();
              setMultiSelect(!multiSelect);
            }}>
            <CheckSquare className="size-3.5" aria-hidden="true" />{copy.multiSelect}
          </button>
        </div>
      )}
      {selectedIds.length > 1 && (
        <p role="status" className="devax-status justify-center text-xs">{copy.selected(selectedIds.length)}</p>
      )}
      <Popover open={activeMenuIndex >= 0} onOpenChange={open => { if (!open) setMenuSlideId(null); }}>
        <PopoverAnchor virtualRef={menuAnchor} />
        <DndContext sensors={sensors} collisionDetection={closestCenter} onDragEnd={({ active, over }) => {
          if (over) slideManagement.dropSlide(String(active.id), String(over.id));
        }}>
          <div ref={thumbnailScrollRef} data-testid="slide-thumbnail-scroll" role="navigation" aria-label={t("thumbnails")}
            className="slide-theme min-h-0 flex-1 space-y-2 overflow-y-auto overscroll-contain p-1">
            <SortableContext items={slides.map((slide, index) => slide.id ?? String(index))}
              strategy={verticalListSortingStrategy} disabled={!canReorder}>
              {slides.map((slide, index) => {
                const multiMarked = Boolean(slide.id && selectedIds.length > 1 && selectedIds.includes(slide.id));
                const flag = flaggedSlides[flaggedSlideKey(slide, index)] ?? null;
                const navigate = () => slideManagement.selectSlide(
                  index, multiSelect ? "toggle" : "single", displayMode === "rail" || !multiSelect,
                );
                return (
                  <div key={slide.id || index} className={`group relative rounded-xl ${multiMarked ? "ring-2 ring-violet-500" : ""}`}
                    role={multiMarked ? "group" : undefined}
                    aria-label={multiMarked ? `${t("slide", { index: index + 1 })}, ${copy.selected(selectedIds.length)}` : undefined}
                    onClickCapture={event => {
                      if (!event.shiftKey && !event.ctrlKey && !event.metaKey) return;
                      if (!(event.target instanceof Element) || !event.target.closest('[data-testid^="slide-thumbnail-select-"]')) return;
                      event.stopPropagation();
                      event.preventDefault();
                      slideManagement.selectSlide(index, event.shiftKey ? "range" : "toggle", displayMode === "rail");
                    }}
                    onKeyDownCapture={event => handleThumbnailKey(event, index, slide.id)}
                    onContextMenu={event => {
                      if (!showActions || !slide.id) return;
                      event.preventDefault();
                      openMenu(slide.id, thumbnail(index) ?? event.currentTarget);
                    }}>
                    {canReorder ? (
                      <SortableSlide slide={slide} index={index} selectedSlide={selectedSlide}
                        previewScale={previewScale} flag={flag} onSlideClick={navigate} />
                    ) : (
                      <SlideThumbnailCard slide={slide} index={index} selected={selectedSlide === index}
                        previewScale={previewScale} flag={flag} onClick={navigate} />
                    )}
                    {showActions && slide.id && (
                      <button type="button" aria-label={copy.pageActionsFor(index + 1)} aria-haspopup="dialog"
                        aria-expanded={menuSlideId === slide.id}
                        className={`devax-btn devax-btn--sm devax-btn--icon absolute top-1 left-1 z-10 ${displayMode === "rail" ? "opacity-0 focus:opacity-100 group-hover:opacity-100 [@media(pointer:coarse)]:opacity-100" : ""}`}
                        onClick={event => openMenu(slide.id!, event.currentTarget)}>
                        <Ellipsis className="size-4" aria-hidden="true" />
                      </button>
                    )}
                  </div>
                );
              })}
            </SortableContext>
          </div>
        </DndContext>
        {menuSlideId && activeMenuIndex >= 0 && (
          <PopoverContent aria-label={copy.pageActionsFor(activeMenuIndex + 1)} side="right" align="start"
            className="devax-panel z-[80] w-max max-w-[calc(100vw-1rem)] p-2"
            onCloseAutoFocus={event => {
              event.preventDefault();
              menuAnchor.current?.focus({ preventScroll: true });
            }}>
            <div className="grid gap-1">
              {(["add", "duplicate", "delete"] as const).map(action => {
                const reason = slideManagement.actionReason(action, menuSlideId);
                return (
                  <button key={action} type="button" className="devax-btn devax-btn--ghost devax-btn--sm !justify-start"
                    disabled={Boolean(reason)} title={reason} data-testid={`stored-template-slide-${action}`}
                    aria-keyshortcuts={action === "add" ? "Control+M Meta+M" : action === "duplicate" ? "Control+D Meta+D" : "Delete"}
                    onClick={() => { slideManagement.runAction(action, menuSlideId); setMenuSlideId(null); }}>
                    {copy[action]}
                  </button>
                );
              })}
              {([-1, 1] as const).map(step => (
                <button key={step} type="button" className="devax-btn devax-btn--ghost devax-btn--sm !justify-start"
                  disabled={!slideManagement.canMove(menuSlideId, step)}
                  aria-keyshortcuts={step === -1 ? "Alt+ArrowUp" : "Alt+ArrowDown"}
                  onClick={() => { slideManagement.move(menuSlideId, step); setMenuSlideId(null); }}>
                  {step === -1 ? copy.moveUp : copy.moveDown}
                </button>
              ))}
            </div>
          </PopoverContent>
        )}
      </Popover>
      {showActions && (
        <div className="devax-actions justify-center">
          <button type="button" className="devax-btn devax-btn--ghost devax-btn--sm"
            data-testid="side-panel-add-slide" disabled={Boolean(addReason)} title={addReason}
            onClick={() => slideManagement.runAction("add")}>
            <Plus className="size-3.5" aria-hidden="true" />{copy.add}
          </button>
          {selectedIds.length > 1 && actionTarget && ([-1, 1] as const).map(step => (
            <button key={step} type="button" className="devax-btn devax-btn--ghost devax-btn--sm"
              disabled={!slideManagement.canMove(actionTarget, step)}
              onClick={() => slideManagement.move(actionTarget, step)}>
              {step === -1 ? copy.moveUp : copy.moveDown}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

export default function SidePanel(props: SidePanelProps) {
  return props.slideManagement
    ? <SidePanelContents {...props} slideManagement={props.slideManagement} />
    : <StandaloneSidePanel key={props.presentationId} {...props} />;
}
