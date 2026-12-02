"""Bounded geometry facts from the admitted template, never template prose."""
from __future__ import annotations

from services.svg_templates.chapters import chapter_from_context
from services.svg_templates.generation import context_frame, template_page_context, template_selection


MAX_FRAME_REGIONS = 256


def template_review_page(snapshot, payload, *, index, count, content, chapter=None):
    selection = template_selection(snapshot)
    saved = payload.get("svg_template_page")
    if selection is None or selection.get("mode") != "template-redesign" or saved is None:
        return None
    if not isinstance(saved, dict) or not isinstance(content, str):
        raise ValueError("svg_template_review_context_mismatch")
    # Recompute from the pinned frame and the exact page source. A digest supplied
    # by a page alone cannot assert geometry or optional-header state.
    expected = template_page_context(snapshot, index, count, content,
        role=saved.get("role"), chapter=chapter or chapter_from_context(saved), saved_context=saved)
    if saved != expected:
        raise ValueError("svg_template_review_context_mismatch")
    frame = context_frame(snapshot, expected)
    regions = []
    for element in frame.elements[:MAX_FRAME_REGIONS]:
        region = dict(kind=element.kind, layer=element.layer,
                      bounds=element.bounds.model_dump(mode="json"))
        field = element.header_field
        if field is not None:
            region["headerField"] = dict(key=field.key, hideWhenMissing=field.hide_when_missing)
            if field.key == "governing":
                # The governing slot permits only the current exact lead and
                # always hides when absent; template_page_context verifies it.
                region["headerField"]["state"] = (
                    "bound" if expected["dynamic_values"].get("governing") else "hidden")
                region["headerField"]["bounds"] = (element.text_region or element.bounds).model_dump(mode="json")
        regions.append(region)
    facts = dict(schemaVersion="svg-template-review-facts/v1", pageIndex=index, pageCount=count,
        selectionDigest=selection["digest"], frameDigest=expected["frame_digest"],
        adaptationDigest=expected["adaptation_digest"], pageContextDigest=expected["digest"],
        coordinateSpace="slide-canvas-pixels", canvas=dict(width=frame.source_canvas.width_px,
                                                          height=frame.source_canvas.height_px),
        frameRole=frame.role, sourcePage=frame.source_page, bodyRegion=frame.body_region.model_dump(mode="json"),
        authoringBodyRegion=expected["body_region"],
        forbiddenRegions=[box.model_dump(mode="json") for box in frame.forbidden_regions[:MAX_FRAME_REGIONS]],
        forbiddenRegionCount=len(frame.forbidden_regions), frameRegions=regions,
        frameRegionCount=len(frame.elements))
    return facts


async def saved_template_review_context(session, presentation, slides, indices):
    """Read only the current owner's frozen material and bind to ordered pages."""
    from services.svg_templates.selection_material import ensure_snapshot_material

    snapshot = ((presentation.theme or {}).get("svg") or {}).get("styleSnapshot") or {}
    selection = template_selection(snapshot)
    if selection is None or selection.get("mode") != "template-redesign":
        return None
    from services.svg_template_page_lifecycle import saved_template_page_chapter
    await ensure_snapshot_material(session, snapshot)
    pages = []
    for index in indices:
        slide = slides[index]
        content = slide.content or {}
        payload = content.get("svgReceipt") or {}
        facts = template_review_page(snapshot, payload, index=index, count=len(slides),
            content=content.get("source"), chapter=saved_template_page_chapter(
                presentation, slide, payload.get("svg_template_page")))
        pages.append(facts)
    return {"schemaVersion": "svg-template-review-context/v1", "pages": pages} if any(pages) else None
