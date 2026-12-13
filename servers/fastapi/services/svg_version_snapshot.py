"""Bind versioned SVG pages to the exact template selection that published them."""
from copy import deepcopy
from xml.etree.ElementTree import ParseError

from utils.hashing import canonical_json_digest


# Same first-slide slot as svg_templates.presentation_apply.checkpoint_header.
TEMPLATE_SNAPSHOT = "_templateHeaderSnapshot"
TEMPLATE_BINDING = "_templateVersionDigest"


def _is_template(snapshot):
    selection = snapshot.get("svg_template") if isinstance(snapshot, dict) else None
    return isinstance(selection, dict) and selection.get("mode") == "template-redesign"


def _binding(slides, snapshot):
    # Page receipts bind paint and source, but do not contain the slide UUID.
    return canonical_json_digest({
        "snapshot": snapshot,
        "outlines": slides[0]["_outlines"],
        "pages": [
            [slide.get("presentation"), slide.get("id"), slide.get("index"),
             slide["content"]["svgReceipt"]["svg_template_page"]["digest"]]
            for slide in slides
        ],
    }, allow_nan=True)


async def _load_snapshot(session, snapshot):
    from services.svg_templates.generation import template_selection
    from services.svg_templates.selection_material import ensure_snapshot_material

    if not _is_template(snapshot) or ("digest" in snapshot and snapshot["digest"] != canonical_json_digest(
            {key: value for key, value in snapshot.items() if key != "digest"}, allow_nan=True)):
        raise ValueError("svg_version_template_snapshot_invalid")
    template_selection(snapshot)
    await ensure_snapshot_material(session, snapshot)


async def freeze_template_snapshot(session, presentation, slides):
    snapshot = ((presentation.theme or {}).get("svg") or {}).get("styleSnapshot")
    if not _is_template(snapshot):
        if any("svg_template_page" in ((slide.get("content") or {}).get("svgReceipt") or {})
               for slide in slides):
            raise ValueError("svg_version_template_snapshot_missing")
        return
    await _load_snapshot(session, snapshot)
    slides[0][TEMPLATE_SNAPSHOT] = deepcopy(snapshot)
    try:
        slides[0][TEMPLATE_BINDING] = _binding(slides, snapshot)
    except (KeyError, TypeError) as error:
        raise ValueError("svg_version_template_binding_invalid") from error


async def restored_template_metadata(session, presentation, dumps, current, restored, outlines):
    """Validate without writing. Never derive a historical map from current positions."""
    metadata = (presentation.theme or {}).get("svg") or {}
    live = metadata.get("styleSnapshot")
    first = dumps[0]
    if not _is_template(live):
        if (TEMPLATE_SNAPSHOT in first or TEMPLATE_BINDING in first
                or any("svg_template_page" in (slide.content.get("svgReceipt") or {}) for slide in restored)):
            raise ValueError("svg_version_template_snapshot_missing")
        return None

    from services.svg_template_page_lifecycle import validate_saved_template_page
    from services.svg_templates.chapters import chapter_from_context

    # Legacy header checkpoints carry the snapshot alone. Other legacy versions
    # must prove every page against the existing selection, without rewriting it.
    snapshot = first.get(TEMPLATE_SNAPSHOT, live)
    try:
        if TEMPLATE_BINDING in first:
            if TEMPLATE_SNAPSHOT not in first or first[TEMPLATE_BINDING] != _binding(dumps, snapshot):
                raise ValueError("svg_version_template_binding_invalid")
        elif [slide.id for slide in restored] != [slide.id for slide in current]:
            raise ValueError("svg_version_template_identity_unproven")
        await _load_snapshot(session, snapshot)
        pin = snapshot["svg_template"].get("template_pin")
        if pin != live["svg_template"].get("template_pin"):
            from services.svg_templates.catalog import admitted_template_version
            if not isinstance(pin, dict):
                raise ValueError("svg_version_template_pin_missing")
            await admitted_template_version(session, pin, allow_archived=True)
        for index, slide in enumerate(restored):
            page = outlines["slides"][index]
            chapter = page.get("chapter")
            if chapter is None:
                chapter = chapter_from_context(slide.content["svgReceipt"]["svg_template_page"])
            validate_saved_template_page(snapshot, slide, index=index, count=len(restored),
                                         chapter=chapter, role=page.get("page_role"))
    except (AttributeError, KeyError, TypeError, ParseError) as error:
        raise ValueError("svg_version_template_binding_invalid") from error

    result = {**metadata, "styleSnapshot": deepcopy(snapshot)}
    if "templatePin" in metadata and pin is not None:
        result["templatePin"] = deepcopy(pin)
    return result
