"""Freeze the measured Studio frame without retaining any hydrated template assets."""
from contextvars import ContextVar
from dataclasses import dataclass
from math import isfinite
from types import MappingProxyType
from typing import Mapping
from weakref import ReferenceType, ref

from lxml import etree

from models.svg_template_frame import FrameRect
from services.source_content.security import secure_xml
from services.svg_contract import source_digest
from services.svg_templates.frame_composition import validate_body_paint
from services.svg_templates.header_fields import field_dependencies
from services.svg_text_defaults import _inherited
from services.svg_text_overlap import comparison_fragments
from utils.hashing import canonical_json_digest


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


@dataclass(frozen=True)
class MeasurementPlan:
    theme_digest: str
    pages: Mapping[str, tuple[int, int]]
    frame_set: ReferenceType


# restore_frames runs once in the composition task. Its page tasks inherit just
# these immutable identities, never a package, session, or unscoped font cache.
_plan: ContextVar[MeasurementPlan | None] = ContextVar("studio_measurement_plan", default=None)


def start_measurement(theme, numbers, frames):
    pages = {f"source-{number}": (index, number) for index, number in enumerate(numbers)}
    if len(pages) != len(numbers):
        raise ValueError("studio_frame_selection_changed")
    _plan.set(MeasurementPlan(theme.binding_sha256, MappingProxyType(pages), ref(frames)))


def frame_evidence(svg, quality, frame, adaptation, values, *, theme_digest, number, index, count):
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
    proof = measured_frame(root, frame, quality)
    evidence = {
        **proof, "schema_version": "studio-registered-measurement/v1",
        "theme_binding_sha256": theme_digest, "svg_digest": quality["source_digest"],
        "source_number": number, "page_index": index, "page_count": count,
        "frame_id": frame.frame_id, "adaptation_id": adaptation["adaptation_id"],
        "adaptation_digest": adaptation["digest"], "dynamic_values": values,
    }
    return {**evidence, "digest": canonical_json_digest(evidence)}


def measured_binding(record, canvas, quality):
    binding = record["registered_binding"]
    plan = _plan.get()
    # A previous task using even the same approved digest cannot authorize this page.
    frames = plan.frame_set() if plan is not None else None
    if (frames is None or not any(binding.adaptation is a for a in frames.adaptations)
            or canvas != binding.adaptation.target_canvas):
        raise ValueError("studio_frame_measurement_unbound")
    # This is the source record ID produced by source_preview, not a slide index.
    page = plan.pages.get(record["page"]["id"])
    if page is None:
        raise ValueError("studio_frame_page_unbound")
    index, number = page
    return frame_evidence(
        record["svg"], quality, binding.frame,
        {"adaptation_id": binding.adaptation.adaptation_id, "digest": binding.adaptation.digest},
        binding.dynamic_values, theme_digest=plan.theme_digest, number=number,
        index=index, count=len(plan.pages),
    )
