"""Use an approved, complete body layout identically in preview and generation."""
from __future__ import annotations

from xml.etree import ElementTree as ET

from utils.hashing import canonical_json_digest
from utils.svg_validation import SVG_NS

from .extraction.design_patterns import ADAPTIVE_REVISION


def materialize_body(component):
    from services.generation_core.drivers.svg.native_declarations import extract_native_declarations

    width, height = component.canvas
    root = ET.Element(f"{{{SVG_NS}}}svg", width=str(width), height=str(height),
                      viewBox=f"0 0 {width} {height}")
    ET.SubElement(root, f"{{{SVG_NS}}}g", id=component.marker)
    if not component.materialize(root):
        raise ValueError("svg_template_component_unavailable")
    # Preserve the export declaration separately. Unsupported native charts
    # still have their original SVG marks and the reason for the decline.
    declarations = extract_native_declarations(root)
    return ET.tostring(root, encoding="unicode"), declarations


def _complete_page(snapshot, content, index, count, role, intent, chapter=None):
    from services.svg_authoring_profile import read_quality_recovery_policy
    from .generation import template_authoring_inputs, template_page_context

    if role != "body" or not content.lstrip().startswith("{"):
        return None
    context = template_page_context(snapshot, index, count, content, role=role, chapter=chapter)
    if not context or "rendered_narrative" not in context:
        return None
    _, component = template_authoring_inputs(
        context, content, snapshot=snapshot, visual_intent=intent, allow_component=True,
        quality_policy=read_quality_recovery_policy(snapshot),
    )
    if component is None or component.layout is None:
        return None
    svg, native = materialize_body(component)
    proof = canonical_json_digest({"page": context["digest"], "layout": component.layout,
                                   "content": content, "svg": svg, "native": native})
    return svg, native, component.pattern, proof


def complete_deck_plan(request, outline, roles, snapshot, has_source_assets, intents):
    """No optional illustration planning if the exact supplied deck is already covered."""
    selection = (snapshot or {}).get("svg_template") or {}
    if (selection.get("comparison_guidance") != ADAPTIVE_REVISION
            or selection.get("mode") != "template-redesign" or not selection.get("approved_design")
            or has_source_assets is not False or not getattr(request, "slides_markdown", None)
            or any(getattr(request, key, None) for key in (
                "instructions", "files", "reference_snapshot_ids", "_reference_snapshots",
                "svg_design_reference_snapshot_id", "svg_design_skill_pin", "master_pin",
                "_svg_uploaded_design_reference", "_source_content_svg_reflow", "_raster_reconstruction"))
            or any(snapshot.get(key) for key in (
                "source_template_binding", "source_authoring_contract", "common_header", "master_template"))):
        return None
    contents = [slide.content for slide in outline.slides]
    if (contents != request.slides_markdown or len(roles) != len(contents)
            or not intents or len(intents) != len(contents)):
        return None
    proofs = []
    for index, content in enumerate(contents):
        result = _complete_page(snapshot, content, index, len(contents), roles[index], intents[index])
        if not result:
            return None
        proofs.append(result[-1])
    return proofs


def compose_planned_page(snapshot, content, index, count, role, intent, chapter, proofs):
    from services.generation_core.authoring.author_slide_svg import SvgAuthorResult
    from services.svg_contract import SVG_CONTRACT_VERSION, source_digest

    result = _complete_page(snapshot, content, index, count, role, intent, chapter)
    if not result or not isinstance(proofs, list) or len(proofs) != count or result[-1] != proofs[index]:
        raise ValueError("svg_template_page_context_changed")
    svg, native, pattern, proof = result
    receipt = dict(contract_version=SVG_CONTRACT_VERSION, style_digest=snapshot["digest"],
                   source_digest=source_digest(svg), validation_error=None, model_calls=0,
                   authoring_path="server_template_layout",
                   template_component={"pattern": pattern, "outcome": "expanded", "digest": proof})
    return SvgAuthorResult(svg, "", receipt, native_declarations=native)
