import type { WorkspaceCommandRequest } from "./types";

export type EditDeck = { slides?: unknown; theme?: unknown; revision?: unknown; id?: unknown };
export type SlideReference = { id: string; index: number };

export function slideReferencesFor(deck?: EditDeck | null): SlideReference[] {
  if (!Array.isArray(deck?.slides)) return [];
  const ids = new Set<string>();
  const references: SlideReference[] = [];
  for (const [index, slide] of deck.slides.entries()) {
    const id = slide?.id;
    if (typeof id !== "string" || !id.trim() || ids.has(id) ||
        (slide.index !== undefined && slide.index !== index)) return [];
    ids.add(id);
    references.push({ id, index });
  }
  return references;
}

export function viewedSlideFor(
  slides: SlideReference[], index?: number, id?: string,
): SlideReference | undefined {
  const slide = index === undefined ? slides.find((item) => item.id === id) : slides[index];
  return id === undefined || slide?.id === id ? slide : undefined;
}

export function editTargetMatches(
  request: WorkspaceCommandRequest, deck: EditDeck | null | undefined,
  presentationId: string, revision: number | undefined,
) {
  const { context, commandType, expectedRevision } = request;
  if (!context || typeof revision !== "number" || !Number.isSafeInteger(revision) || revision < 0 || expectedRevision !== revision ||
      (deck?.id !== undefined && deck.id !== presentationId) ||
      (deck?.revision !== undefined && deck.revision !== revision)) return false;
  const slides = slideReferencesFor(deck);
  if (!slides.length) return false;
  if (commandType === "presentation.edit") {
    if (context.scope === "subset") {
      const indices = context.slide_indices;
      return Object.keys(context).every(key => ["scope", "slide_indices", "assetIds"].includes(key)) &&
        Array.isArray(indices) && indices.length >= 2 && indices.length < slides.length &&
        indices.every((index, position) => Number.isSafeInteger(index) && !!slides[index] &&
          (position === 0 || index > indices[position - 1]));
    }
    return context.scope === "all" && Object.keys(context).every(
      (key) => key === "scope" || key === "assetIds",
    );
  }
  const indices = context.slide_indices;
  if (!Array.isArray(indices) || indices.length !== 1 || !Number.isSafeInteger(indices[0])) return false;
  const slide = slides[indices[0]];
  if (!slide) return false;
  const direct = context.svg_direct_edit;
  if (direct && typeof direct === "object") {
    return Object.keys(context).length === 2 &&
      "index" in direct && direct.index === slide.index &&
      "slide_id" in direct && direct.slide_id === slide.id &&
      "expected_revision" in direct && direct.expected_revision === revision;
  }
  const current = context.currentSlide;
  const allowed = ["scope", "current_slide", "current_slide_id", "currentSlide", "slide_id",
    "slide_index", "slide_indices", "assetIds"];
  return Object.keys(context).every((key) => allowed.includes(key)) &&
    context.scope === "current" && context.slide_id === slide.id &&
    context.current_slide_id === slide.id && context.current_slide === slide.index &&
    context.slide_index === slide.index &&
    (current === undefined || (current !== null && typeof current === "object" &&
      "slideId" in current && current.slideId === slide.id &&
      "index" in current && current.index === slide.index));
}
