"""Studio-authored inline SVG, with no source-slot or template export attestation."""
from math import isfinite

from lxml import etree

from models.svg_template_frame import FrameRect
from services.document_canvas import canvas_digest
from services.source_content.security import secure_xml
from services.svg_templates.frame_composition import BODY_ID, render_frame_groups, validate_body_paint
from services.svg_templates.frame_fonts import font_validation_scope
from services.svg_templates.frame_ooxml import svg_node, xml_digest
from services.svg_text_defaults import _inherited
from services.svg_text_overlap import comparison_fragments


@font_validation_scope()
def checked_composition(svg, canvas, binding):
    """Compare both layers and the unmodified root of compose_frame_svg."""
    frame = binding.frame
    if canvas is None or canvas_digest(frame.source_canvas) != canvas_digest(canvas) or any(
        issue.severity == "blocked" for issue in frame.issues
    ):
        raise ValueError("studio_frame_incompatible")
    if frame.fixed_glyph_preview is not None:
        # The inline renderer cannot authorize a fixed-glyph screen projection.
        raise ValueError("studio_fixed_glyph_preview_unsupported")
    root = secure_xml(svg.encode(), part_name="studio.svg")
    expected = svg_node("svg", width=canvas.width_px, height=canvas.height_px,
                        viewBox=f"0 0 {canvas.width_px} {canvas.height_px}")
    body = svg_node("g", id=BODY_ID)
    if (root.tag != expected.tag or root.attrib != expected.attrib or len(root) != 3
            or root[1].tag != body.tag or root[1].attrib != body.attrib):
        raise ValueError("studio_frame_structure_changed")
    layers = render_frame_groups(frame, dynamic_values=binding.dynamic_values)
    if any(xml_digest(actual) != xml_digest(wanted)
           for actual, wanted in zip((root[0], root[2]), layers, strict=True)):
        raise ValueError("studio_frame_changed")
    return root


def _paint_bounds(root, metrics):
    """Project browser ink and visible strokes onto the registered body region."""
    measured = {item["qid"]: item for item in metrics["elements"]}
    parents = {child: parent for parent in root.iter() for child in parent}
    qids = {node: f"svg-{i}" for i, node in enumerate(root.iter())}
    for node in root[1].iter():
        tag = etree.QName(node).localname
        if tag == "g" or (tag in {"text", "tspan"} and not "".join(node.itertext()).strip()):
            continue
        item = measured.get(qids[node])
        if item is None:
            raise ValueError("studio_body_measurement_missing")
        if not item["css_visible"] or item["effective_opacity"] <= 0:
            continue
        if tag == "tspan" and not item.get("has_owned_text"):
            continue
        rects = ([rect for rect, _ in comparison_fragments(item)]
                 if item.get("has_owned_text") else [item["bbox"]])
        if not rects:
            raise ValueError("studio_body_measurement_missing")
        margin = 0
        if _inherited(node, "stroke", parents, "none") != "none":
            margin = float(_inherited(node, "stroke-width", parents, "1")) / 2
            if tag in {"path", "polyline", "polygon"} and _inherited(
                node, "stroke-linejoin", parents, "miter"
            ) == "miter":
                margin *= float(_inherited(node, "stroke-miterlimit", parents, "4"))
            if not isfinite(margin) or margin < 0:
                raise ValueError("studio_body_stroke_invalid")
        for rect in rects:
            x, y, w, h = (float(rect[key]) for key in ("x", "y", "width", "height"))
            if not all(map(isfinite, (x, y, w, h))) or min(w, h) < 0:
                raise ValueError("studio_body_bounds_invalid")
            yield FrameRect(x=x - margin, y=y - margin, width=w + 2 * margin, height=h + 2 * margin)


def measured_frame(root, frame, quality):
    fonts = quality.get("trusted_font_materialization") or {}
    if (quality.get("measurement_complete") is not True or fonts.get("worker_materialized") is not True
            or fonts.get("manifest_digest") != frame.font_manifest.digest):
        raise ValueError("studio_frame_measurement_unverified")
    proof = validate_body_paint(frame, tuple(_paint_bounds(root, quality["browser_metrics"])))
    return {**proof, "font_manifest_digest": frame.font_manifest.digest}
