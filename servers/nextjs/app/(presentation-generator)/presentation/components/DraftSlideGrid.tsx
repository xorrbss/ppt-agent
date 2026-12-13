"use client";

import { useEffect, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { useGenerationCopy } from "../../generation-workspace/generationCopy";
import {
  countRenderedTiles, draftImageUrl, newestRenderedIndex, renderedPercent,
  type DraftTile,
} from "./draftGridModel";

type Props = {
  presentationId: string;
  jobId: string;
  tiles: DraftTile[];
  failedPages: ReadonlySet<number>;
  refresh: number;
  stopped: boolean;
  qualityLabel: (quality: string) => string;
  onOpen: (pageIndex: number) => void;
};

function RenderedTileImage({ url, alt, failedText }: { url: string; alt: string; failedText: string }) {
  // Keyed by url at the call site, so a re-rendered page starts unloaded again and fades in.
  const [loaded, setLoaded] = useState(false);
  const [failed, setFailed] = useState(false);
  if (failed) {
    return <span className="absolute inset-0 flex items-center justify-center p-2 text-center text-xs text-red-700">{failedText}</span>;
  }
  return <img src={url} alt={alt} loading="lazy" decoding="async"
    onLoad={() => setLoaded(true)} onError={() => setFailed(true)}
    className={`absolute inset-0 h-full w-full bg-white object-contain transition-opacity duration-300 motion-reduce:transition-none ${loaded ? "opacity-100" : "opacity-0"}`} />;
}

/** Responsive grid of every page of the deck; finished pages show their saved render. */
export default function DraftSlideGrid({ presentationId, jobId, tiles, failedPages, refresh, stopped, qualityLabel, onOpen }: Props) {
  const t = useTranslations("generationActivity");
  const progress = useTranslations("presentationGenerationProgress");
  const copy = useGenerationCopy();
  const rootRef = useRef<HTMLDivElement>(null);
  const [following, setFollowing] = useState(true);
  const previousTiles = useRef(tiles);
  const latestIndex = useRef<number | null>(null);
  const rendered = countRenderedTiles(tiles);
  const percent = renderedPercent(rendered, tiles.length);

  useEffect(() => {
    const scroller = rootRef.current?.parentElement;
    if (!scroller || stopped) return;
    const pause = () => setFollowing(false);
    const pauseOnKey = (event: KeyboardEvent) => {
      if (["ArrowDown", "ArrowUp", "PageUp", "PageDown", "Home", "End", " "].includes(event.key)) pause();
    };
    const pauseOnPointer = (event: PointerEvent) => {
      if (event.target === scroller) pause();
    };
    scroller.addEventListener("wheel", pause, { passive: true });
    scroller.addEventListener("touchmove", pause, { passive: true });
    scroller.addEventListener("pointerdown", pauseOnPointer);
    scroller.addEventListener("keydown", pauseOnKey);
    return () => {
      scroller.removeEventListener("wheel", pause);
      scroller.removeEventListener("touchmove", pause);
      scroller.removeEventListener("pointerdown", pauseOnPointer);
      scroller.removeEventListener("keydown", pauseOnKey);
    };
  }, [stopped]);

  const reveal = (index: number | null) => {
    if (index === null) return;
    const tile = rootRef.current?.querySelector<HTMLElement>(`[data-tile-index="${index}"]`);
    const scroller = rootRef.current?.parentElement;
    if (!tile || !scroller) return;
    const view = scroller.getBoundingClientRect();
    const bounds = tile.getBoundingClientRect();
    if (bounds.bottom > view.bottom) scroller.scrollTop += bounds.bottom - view.bottom;
    else if (bounds.top < view.top) scroller.scrollTop -= view.top - bounds.top;
  };

  useEffect(() => {
    const previous = previousTiles.current;
    previousTiles.current = tiles;
    if (stopped || previous === tiles) return;
    // Parallel renderers can fill a gap before a previously rendered higher page.
    const added = tiles.filter((tile) => tile.state === "rendered" && previous[tile.index]?.state !== "rendered");
    const newest = added.at(-1);
    if (!newest) return;
    latestIndex.current = newest.index;
    if (following) reveal(newest.index);
  }, [tiles, following, stopped]);

  return <div ref={rootRef}>
    <div className="mb-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-semibold text-slate-900" aria-live="polite">
          {copy.rendered(rendered, tiles.length)}
        </h3>
        {!stopped && <label className="flex cursor-pointer items-center gap-2 text-xs text-slate-700">
          <input type="checkbox" className="h-4 w-4 accent-[var(--devax-primary-strong)]" checked={following}
            onChange={(event) => {
              setFollowing(event.target.checked);
              if (event.target.checked) reveal(latestIndex.current ?? newestRenderedIndex(tiles));
            }} />
          {copy.follow}
        </label>}
      </div>
      <div role="progressbar" aria-valuemin={0} aria-valuemax={tiles.length} aria-valuenow={rendered}
        aria-valuetext={progress("counterValueText", { current: rendered, total: tiles.length })}
        aria-label={t("draft.gridProgressAria")} className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-slate-200">
        <div className="h-full bg-[var(--devax-primary-strong)] transition-all duration-500 motion-reduce:transition-none" style={{ width: `${percent}%` }} />
      </div>
    </div>
    <ul className="grid gap-3" style={{ gridTemplateColumns: "repeat(auto-fill, minmax(min(100%, 14rem), 1fr))" }}>
      {tiles.map((tile) => {
        const page = tile.index + 1;
        const url = tile.state === "rendered" ? draftImageUrl(presentationId, jobId, tile.index, tile.pageVersion) : "";
        const showQuality = tile.state === "rendered" && tile.quality !== "unconfirmed";
        const failed = failedPages.has(tile.index);
        return <li key={tile.index} className="min-w-0">
          <button type="button" data-tile-index={tile.index} onClick={() => onOpen(tile.index)}
            disabled={tile.state !== "rendered" && !failed}
            aria-label={failed ? copy.pageFailed(page)
              : tile.state === "rendered" ? t("draft.tileOpenAria", { page })
              : tile.state === "authored" ? t("draft.tileAuthoredAria", { page }) : t("draft.tilePendingAria", { page })}
            className="relative block aspect-video w-full overflow-hidden rounded-lg border border-slate-200 bg-white text-left focus-visible:ring-2 focus-visible:ring-violet-700 focus-visible:ring-offset-2 enabled:hover:border-violet-400">
            {tile.state === "rendered"
              ? <RenderedTileImage key={`${url}:${refresh}`} url={url} alt={t("draft.imageAlt", { page })} failedText={t("draft.tileImageFailed")} />
              : <span aria-hidden className={`absolute inset-0 flex items-center justify-center text-xs ${failed ? "bg-red-50 text-red-800" : "bg-slate-100 text-slate-600"}`}>
                {failed ? copy.pageFailed(page) : tile.state === "authored" ? t("draft.tileAuthored") : progress("state_pending")}
              </span>}
          </button>
          <div className="mt-1 flex flex-wrap items-center justify-between gap-1 text-xs text-slate-600">
            <span>{t("draft.pageLabel")} {page}</span>
            {failed && tile.state === "rendered" ? <span className="text-red-700">{copy.pageFailed(page)}</span>
              : showQuality && <span>{qualityLabel(tile.quality)}</span>}
          </div>
        </li>;
      })}
    </ul>
  </div>;
}
