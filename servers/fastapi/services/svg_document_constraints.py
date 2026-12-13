"""Project known SVG editing and export restrictions without resolving assets or loading fonts."""

from services.svg_templates.selection_material import SELECTION_SCHEMA_V1, SELECTION_SCHEMAS


def svg_export_block_reason(
    export_format: str, *, source_preserved: bool, template_redesign: bool = False,
    missing_font_manifest: bool = False, source_template_v4: bool = False,
) -> str | None:
    if source_preserved and export_format != "pptx":
        return "svg_source_export_format_unsupported"
    if template_redesign and missing_font_manifest:
        return "svg_template_font_manifest_missing"
    if template_redesign and source_preserved and not source_template_v4:
        return "svg_template_font_export_unsupported"
    return None


def _mapping(value) -> dict:
    return value if isinstance(value, dict) else {}


def svg_source_preserved(theme, slide) -> bool:
    svg = _mapping(_mapping(theme).get("svg"))
    receipt = _mapping(_mapping(slide.content).get("svgReceipt"))
    return svg.get("sourcePreservation") is not None or receipt.get("source_preservation") is not None


def require_local_svg_edit(presentation, target) -> None:
    from services.svg_document_mutations import _raster_pin

    # The lightweight owner projection cannot attest the raster approval pin.
    if svg_source_preserved(presentation.theme, target) or _raster_pin(target) is not None:
        raise ValueError("svg_local_edit_source_preservation_unsupported")


def svg_direct_edit_block_reason(theme, slide) -> str | None:
    """Cheap stored protections only. A hit map must still prove element eligibility."""
    content = _mapping(slide.content)
    receipt = _mapping(content.get("svgReceipt"))
    if svg_source_preserved(theme, slide) or receipt.get("rasterApprovalPin") is not None:
        return "svg_local_edit_source_preservation_unsupported"
    if receipt.get("fixedGlyphPreview") is not None:
        return "svg_direct_fixed_glyph"
    summary = receipt.get("nativeObjects")
    empty = {"declared": 0, "accepted": 0, "dropped": []}
    if (content.get("nativeObjects") is not None or content.get("nativeChartWitnessSource") is not None
            or summary is not None and (summary != empty or type(summary["declared"]) is not int
                                        or type(summary["accepted"]) is not int)):
        return "svg_direct_native_protected"
    svg = _mapping(_mapping(theme).get("svg"))
    if receipt.get("terminal") is not None or _mapping(svg.get("styleSnapshot")).get("common_header") is not None:
        return "svg_direct_protected"
    return None


def _whole_page_template_candidate(svg, slides) -> bool:
    """Check saved identities only. The export worker verifies their contents and fonts."""
    snapshot = _mapping(svg.get("styleSnapshot"))
    marker = _mapping(svg.get("sourcePreservation"))
    selection = _mapping(snapshot.get("svg_template"))
    binding = _mapping(snapshot.get("source_template_binding"))
    page_ids = binding.get("pageIds")
    whole_page = {"version": "svg-source-whole-page/v1"}
    if (not slides or snapshot.get("source_authoring_contract") != whole_page
            or _mapping(snapshot.get("source_template")).get("composition_mode") != "free-svg"
            or selection.get("mode") != "template-redesign"
            or not isinstance(selection.get("schema_version"), str)
            or selection["schema_version"] not in SELECTION_SCHEMAS
            or not _mapping(selection.get("template_pin")) or not selection.get("digest")
            or binding.get("version") != "svg-source-registered-template/v1"
            or binding.get("selectionDigest") != selection["digest"]
            or binding.get("templatePin") != selection["template_pin"]
            or not binding.get("sourceDigest") or not binding.get("manifestDigest")
            or marker.get("schemaVersion") != "svg-source-preservation/v1"
            or binding["manifestDigest"] != marker.get("manifestDigest")
            or type(marker.get("pageCount")) is not int or marker["pageCount"] != len(slides)
            or not isinstance(page_ids, list) or len(page_ids) != len(slides)
            or not all(isinstance(key, str) and key for key in page_ids)
            or len(set(page_ids)) != len(page_ids)):
        return False
    for index, slide in enumerate(slides):
        saved = _mapping(_mapping(getattr(slide, "content", None)).get("svgReceipt"))
        receipt = _mapping(saved.get("source_preservation"))
        frame = _mapping(receipt.get("template_composition"))
        page = _mapping(saved.get("svg_template_page"))
        if (receipt.get("source_authoring_contract") != whole_page
                or receipt.get("source_page_id") != page_ids[index]
                or receipt.get("source_page_index") != index
                or receipt.get("source_digest") != binding["sourceDigest"]
                or receipt.get("manifest_digest") != binding["manifestDigest"]
                or frame.get("version") != "svg-source-template-composition/v1"
                or not page.get("digest") or frame.get("page_context_digest") != page["digest"]
                or not page.get("frame_digest")
                or _mapping(frame.get("frame")).get("digest") != page["frame_digest"]):
            return False
    return True


def svg_export_unavailable(theme, slides) -> dict[str, str]:
    """Owner view only. The worker still verifies receipts and resolved material."""
    svg = _mapping(_mapping(theme).get("svg"))
    preserved = svg.get("sourcePreservation") is not None or any(
        svg_source_preserved(theme, slide) for slide in slides
    )
    snapshot = _mapping(svg.get("styleSnapshot"))
    selection = _mapping(snapshot.get("svg_template"))
    redesign = selection.get("mode") == "template-redesign" or snapshot.get("source_template_binding") is not None
    source_template_v4 = preserved and redesign and _whole_page_template_candidate(svg, slides)
    # Compact selections deliberately omit the package until the worker resolves it.
    missing = (selection.get("schema_version") == SELECTION_SCHEMA_V1
               and _mapping(selection.get("package")).get("font_manifest") is None)
    result = {}
    for fmt in ("pptx", "pdf"):
        reason = svg_export_block_reason(
            fmt, source_preserved=preserved, template_redesign=redesign,
            missing_font_manifest=missing, source_template_v4=source_template_v4,
        )
        if reason:
            result[fmt] = reason
    return result
