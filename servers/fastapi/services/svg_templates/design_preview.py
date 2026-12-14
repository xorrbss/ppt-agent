"""Read-only, single body-page preview for a published template revision."""
from __future__ import annotations

import asyncio
import base64
from xml.etree import ElementTree as ET

from fastapi import HTTPException

from models.document_canvas import DocumentCanvasMetadata
from models.generate_presentation_request import GeneratePresentationRequest
from services.svg_templates.availability import require_new_template_admission
from services.svg_templates.catalog import admitted_template_version
from services.svg_templates.generation import (
    apply_template_body_quality, compose_template_page, context_frame,
    prepare_template_request, template_authoring_inputs, template_page_context,
    template_selection,
)
from utils.hashing import canonical_json_digest
from utils.svg_validation import SVG_NS


def _body_candidate(snapshot, content, result):
    from services.generation_core.drivers.svg.native_declarations import extract_native_declarations
    from services.generation_core.drivers.svg.visual_intent import build_deck_visual_intents
    from services.svg_authoring_profile import read_quality_recovery_policy
    from services.svg_master_furniture import master_furniture_receipt
    from services.svg_templates.frame_glyphs import validate_frame_glyph_authority
    from services.svg_templates.glyph_fallback import effective_template_font_manifest

    context = template_page_context(snapshot, 0, 1, content, role="body")
    if context is None:
        raise ValueError("svg_template_page_context_missing")
    result.update(frameId=context["frame_id"], pageDigest=context["digest"])
    policy = read_quality_recovery_policy(snapshot)
    intent, = build_deck_visual_intents([content], ["body"], quality_policy=policy)
    facts, component = template_authoring_inputs(
        context, content, snapshot=snapshot, visual_intent=intent, quality_policy=policy,
        allow_component=True,
    )
    if component is None:
        return None

    # Only the generation component can supply paint. Never accept client SVG or
    # invent the remaining narrative that would otherwise require an author.
    width, height = component.canvas
    root = ET.Element(f"{{{SVG_NS}}}svg", width=str(width), height=str(height),
                      viewBox=f"0 0 {width} {height}")
    ET.SubElement(root, f"{{{SVG_NS}}}g", id=component.marker)
    if not component.materialize(root):
        return None
    # Use the same paint-only tree as generation. Native declarations are
    # export metadata and cannot enter the validated SVG or its frame receipt.
    # An unsupported native chart still has its original validated SVG marks.
    # The preview makes no claim about PowerPoint editability.
    extract_native_declarations(root)
    final = compose_template_page(snapshot, ET.tostring(root, encoding="unicode"), context)
    receipt = master_furniture_receipt(final, snapshot, index=0, n=1, width=width,
                                       height=height, template_page_context=context)
    if not receipt:
        raise ValueError("svg_template_furniture_missing")
    frame = context_frame(snapshot, context)
    glyphs = validate_frame_glyph_authority(frame)
    result.update(pattern=component.pattern, automaticFields=list(component.fields))
    # The generation planner owns narrative coverage, including deduplicated
    # frame fields. A component alone cannot account for arbitrary prose.
    if component.layout is not None:
        result["scope"] = "page"
        result["layoutDigest"] = canonical_json_digest(component.layout)
    else:
        result["scope"] = "component"
    return final, context, dict(
        width=width, height=height, physical_canvas=frame.source_canvas,
        required_text=facts.get("required_literals"),
        readability_policy=snapshot.get("readability_policy"), system_furniture=receipt,
        font_manifest=effective_template_font_manifest(snapshot),
        fixed_glyph_preview=glyphs.model_dump(mode="json") if glyphs is not None else None,
    )


async def design_preview(session, *, pin: dict, content: str) -> dict:
    from services.svg_generation_admission import pin_svg_style
    from services.svg_renderer import render_svg_with_metrics
    from utils.renderer_worker_policy import RendererDisabledError
    from utils.renderer_worker_response import RendererIntegrityError, RendererIsolationError

    require_new_template_admission()
    version = await admitted_template_version(session, pin)
    if version.kind != "framed":
        raise HTTPException(422, "svg_template_frame_required")
    canonical = {"templateId": str(version.template_id), "revision": version.revision,
                 "digest": version.digest}
    result = {"templatePin": canonical, "state": "review", "scope": "none"}
    # Registration-only versions also carry reviewed frames. Resolve the same
    # owner-scoped pin and validate material via prepare_template_request.
    size = DocumentCanvasMetadata.model_validate(version.package["source_canvas"]).physical_size
    request = GeneratePresentationRequest(
        content=content, slides_markdown=[content], strategy="svg", common_header_mode="free",
        svg_template_mode="template-redesign", svg_template_pin=canonical,
        svg_canvas={"width_emu": size.width_emu, "height_emu": size.height_emu},
    )
    await prepare_template_request(request, session)
    snapshot = await asyncio.to_thread(pin_svg_style, request)
    selection = template_selection(snapshot)
    if not selection or selection["template_pin"] != canonical:
        raise HTTPException(409, "svg_template_design_pin_conflict")
    if not selection.get("approved_design"):
        return dict(result, reasonCode="svg_template_design_review_required")
    result.update(selectionDigest=selection["digest"], guidanceRevision=selection["comparison_guidance"])
    try:
        candidate = await asyncio.to_thread(_body_candidate, snapshot, content, result)
    except (RecursionError, OverflowError) as error:
        raise HTTPException(422, "svg_template_preview_content_invalid") from error
    if candidate is None:
        return dict(result, reasonCode="svg_template_component_unavailable")

    final, context, render_options = candidate
    try:
        rendered = await render_svg_with_metrics(final, **render_options)
    except (RendererDisabledError, RendererIntegrityError, RendererIsolationError, TimeoutError) as error:
        raise HTTPException(503, "svg_template_preview_render_unavailable") from error
    apply_template_body_quality(rendered.quality, final, snapshot, context)
    if (rendered.quality.get("passed") is not True
            or rendered.quality.get("measurement_complete") is not True or not rendered.png):
        return dict(result, scope="none", reasonCode="svg_template_preview_quality_failed")
    result["previewUrl"] = "data:image/png;base64," + base64.b64encode(rendered.png).decode("ascii")
    if result["scope"] == "component":
        return dict(result, reasonCode="svg_template_narrative_review_required")
    return dict(result, state="ready")
