"use client";

import { createContext, useState, type ReactNode } from "react";
import { useSelector } from "react-redux";
import type { RootState } from "@/store/store";
import { tryResolveServerIssuedPresentationProfile } from "@/lib/presentation-profile";
import { canRequestSvgElementEditor } from "../../presentation/components/presentationFeatureSlots";
import type { Scope } from "./api";

export const EditorContext = createContext<(Scope & { panel: HTMLDivElement }) | null>(null);

/** Mount controls outside the scaled, clipped slide. Other preview consumers have no editor. */
export function SvgEditorHost({ enabled, slideId, index, svg, children }: {
  enabled: boolean;
  slideId: string;
  index: number;
  svg: unknown;
  children: ReactNode;
}) {
  const [panel, setPanel] = useState<HTMLDivElement | null>(null);
  const deck = useSelector((state: RootState) => enabled ? state.presentationGeneration.presentationData : null);
  const saved = deck?.slides?.[index];
  const revision = deck?.revision;
  const eligible = deck?.lifecycle_status === "published" && typeof revision === "number" &&
    Number.isSafeInteger(revision) && !!slideId && saved?.id === slideId && saved.index === index &&
    saved.source_format === "svg" && typeof svg === "string" && svg === saved.svg_content &&
    canRequestSvgElementEditor(tryResolveServerIssuedPresentationProfile(deck));
  const scope = eligible && panel ? {
    panel, presentationId: deck.id, slideId, index, revision, svg,
  } : null;
  return (
    <EditorContext.Provider value={scope}>
      {children}
      {eligible && <div ref={setPanel} className="pointer-events-none absolute inset-0 z-20" />}
    </EditorContext.Provider>
  );
}
