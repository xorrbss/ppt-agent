"""Freeze the measured Studio frame without retaining any hydrated template assets."""
from math import isfinite

from lxml import etree

from models.svg_template_frame import FrameRect
from services.source_content.security import secure_xml
from services.svg_contract import source_digest
from services.svg_templates.frame_composition import validate_body_paint
from services.svg_templates.frame_fonts import font_validation_scope
from services.svg_templates.glyph_fallback import checked_superset
from services.svg_templates.header_fields import field_dependencies
from services.svg_text_defaults import _inherited
from services.svg_text_overlap import comparison_fragments
from utils.hashing import canonical_json_digest

from .source_theme import SHARED_SECTION_LAYOUTS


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


@font_validation_scope()
def measurement_manifest(binding):
    primary = binding.frame.font_manifest
    effective = getattr(binding.origin, "body_font_manifest", None)
    return primary if effective is None else checked_superset(primary, effective)


def measured_frame(root, frame, quality, *, manifest_digest: str):
    fonts = quality.get("trusted_font_materialization") or {}
    if (not manifest_digest or quality.get("measurement_complete") is not True
            or fonts.get("worker_materialized") is not True
            or fonts.get("manifest_digest") != manifest_digest):
        raise ValueError("studio_frame_measurement_unverified")
    proof = validate_body_paint(frame, tuple(_paint_bounds(root, quality["browser_metrics"])))
    return {**proof, "font_manifest_digest": manifest_digest}


def frame_evidence(svg, quality, frame, adaptation, values, *, theme_digest, number, index, count,
                   manifest_digest: str, shared_section=False):
    keys = set(frame.dynamic_fields)
    for element in frame.elements:
        if element.dynamic_key and element.header_field:
            keys.update(field_dependencies(element.header_field))
    if (quality.get("passed") is not True or quality.get("source_digest") != source_digest(svg)
            or not isinstance(values, dict) or set(values) != keys
            or not all(isinstance(v, str) for v in values.values())
            or ("page_number" in values and values["page_number"] != str(number))):
        raise ValueError("studio_frame_measurement_unverified")
    root = secure_xml(svg.encode(), part_name="studio.svg")
    proof = measured_frame(root, frame, quality, manifest_digest=manifest_digest)
    evidence = {
        **proof, "schema_version": "studio-registered-measurement/v1",
        "theme_binding_sha256": theme_digest, "svg_digest": quality["source_digest"],
        "source_number": number, "page_index": index, "page_count": count,
        "frame_id": frame.frame_id, "adaptation_id": adaptation["adaptation_id"],
        "adaptation_digest": adaptation["digest"], "dynamic_values": values,
    }
    if shared_section:
        if frame.role != "body":
            raise ValueError("studio_frame_role_mismatch")
        evidence.update(source_role="section", frame_role="body", assignment="declared-shared")
    return {**evidence, "digest": canonical_json_digest(evidence)}


def measured_binding(record, canvas, quality, manifest_digest: str):
    binding = record["registered_binding"]
    frames, index = binding.origin, binding.page_index
    if (not frames.theme_digest or not 0 <= index < len(frames.numbers)
            or not frames.includes(binding.adaptation)
            or canvas != binding.adaptation.target_canvas):
        raise ValueError("studio_frame_measurement_unbound")
    shared = getattr(binding, "source_role", None) == "section"
    if shared and (frames.body_layout not in SHARED_SECTION_LAYOUTS
                   or binding.frame.frame_id != frames.shared_body_frame_id
                   or any(item.frame.role == "section" for item in frames.roles)):
        raise ValueError("studio_frame_role_mismatch")
    number = frames.numbers[index]
    if record["page"]["id"] != f"source-{number}":
        raise ValueError("studio_frame_page_unbound")
    return frame_evidence(
        record["svg"], quality, binding.frame,
        {"adaptation_id": binding.adaptation.adaptation_id, "digest": binding.adaptation.digest},
        binding.dynamic_values, theme_digest=frames.theme_digest, number=number,
        index=index, count=len(frames.numbers), manifest_digest=manifest_digest,
        shared_section=shared,
    )
