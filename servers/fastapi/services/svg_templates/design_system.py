"""Copy-free model guidance for an admitted template and a sealed page context."""

import re

from utils.hashing import canonical_json_digest
from .design_examples import component_guidance, representative_examples
from .extraction.admission import SCHEMA
from .extraction.composition_palette import registered_colors
from .generation import (
    AUTHORING_MARGIN_PX, _inset, context_frame, template_selection,
)
from .selection_material import template_adaptations, template_package


def _require(condition):
    if not condition:
        raise ValueError("svg_template_design_pin_conflict")


def _tokens(values):
    result = {}
    for key in ("fill", "stroke", "text_color", "accent", "font_size", "font_weight", "stroke_width"):
        if key not in values:
            continue
        items = values[key]
        _require(isinstance(items, list))
        for item in items:
            if key in ("fill", "stroke", "text_color", "accent"):
                _require(isinstance(item, str) and re.fullmatch("#[0-9a-fA-F]{6}", item))
            else:
                _require(type(item) in (float, int) and 0 < item <= 10000)
        result[key] = items[:4]
    return result


def design_system(snapshot: dict, context: dict, content: dict | None = None) -> dict:
    """Consume template_page_context output without replaying or exposing page copy."""
    selection = template_selection(snapshot)
    _require(selection and selection["mode"] == "template-redesign")
    pin = selection.get("template_pin") or {}
    _require(pin.get("templateId") and type(pin.get("revision")) is int and pin["revision"] > 0
             and re.fullmatch(r"sha256:[0-9a-f]{64}", pin.get("digest", ""))
             and snapshot.get("provenance", {}).get("template_pin", pin) == pin)
    if "digest" in snapshot:
        _require(snapshot["digest"] == canonical_json_digest(
            {k: v for k, v in snapshot.items() if k != "digest"}, allow_nan=True))
    revision = selection.get("page_context_revision", 1)
    _require(isinstance(context, dict) and revision in (1, 2, 3)
             and context.get("schema_version") == f"svg-template-page/v{revision}"
             and context.get("digest") == canonical_json_digest(
                 {k: v for k, v in context.items() if k != "digest"})
             and context.get("selection_digest", selection["digest"]) == selection["digest"]
             and 0 <= context["page_index"] < context["page_count"])
    package = template_package(selection)
    frame = context_frame(snapshot, context)
    adaptation = template_adaptations(selection)[frame.frame_id]
    source = next((item for item in package["frames"] if item["frame_id"] == frame.frame_id), None)
    _require(source and source["digest"] == adaptation["source_frame_digest"]
             and selection["canvas"] == adaptation["target_canvas"]
             and frame.frame_id == context["frame_id"] and frame.digest == context["frame_digest"]
             and adaptation["adaptation_id"] == context["adaptation_id"]
             and adaptation["digest"] == context["adaptation_digest"])
    body = _inset(frame.body_region, AUTHORING_MARGIN_PX)
    excluded = [_inset(box, -AUTHORING_MARGIN_PX) for box in frame.forbidden_regions]
    _require(body == context["body_region"] and excluded == context["forbidden_regions"]
             and body["width"] > 0 and body["height"] > 0)
    role = context["role"] if revision == 3 else frame.role
    _require(role in ("body", "cover", "contents", "section", "ending"))

    design = selection.get("approved_design")
    brand, local = {}, {}
    if design is None:
        swatches = selection.get("style_projection", {}).get("tokens", {}).get("palette", [])
        brand = _tokens({"fill": [c for c in swatches if isinstance(c, str) and re.fullmatch("#[0-9a-fA-F]{6}", c)]})
    else:
        _require(design.get("schema_version") == SCHEMA
                 and design.get("registration_digest", package["digest"]) == package["digest"])
        cases = [case for case in design["cases"] if case["source_page"] == frame.source_page]
        _require(len(cases) == 1 and cases[0]["role"] == frame.role)
        brand = _tokens(design["brand"])
        local = _tokens(cases[0].get("local_style", {}))
    style = package.get("component_style") or {}
    palette = {"registration": True, "brand": brand}
    registered_colors(palette, style, table=False)
    colors = {**palette["brand"], **local}
    table = max(style.get("tables", ()), key=lambda item: item["count"], default={})
    typography, components, charts = component_guidance(package, table)
    faces = {}
    for asset in frame.font_manifest.assets:
        faces.setdefault(asset.family, set()).add(asset.weight)
    visible = set(context.get("rendered_narrative", ())) | set(context.get("rendered_frame_fields", ()))
    background = context.get("body_background") or {}
    _require(background.get("tone") in ("light", "dark")
             and re.fullmatch("#[0-9a-fA-F]{6}", background.get("mean_color", "")))
    return {
        "schema": "template-design/v1", "template_digest": pin["digest"], "role": role,
        "canvas": frame.source_canvas.logical_size.model_dump(mode="json", by_alias=True),
        "protected_frame": {
            "frame_id": frame.frame_id, "frame_digest": frame.digest, "role": frame.role,
            "forbidden_regions": excluded,
            "rule": "Keep template furniture intact. Draw only inside the safe body outside exclusions.",
        },
        "safe_body": body,
        "fixed": "Preserve the frame, exclusions, source facts, order and relationships.",
        "flexible": "Adapt example geometry, spacing, type scale and emphasis to fit the safe body.",
        "typography": typography,
        "examples": representative_examples(
            design, role, frame.source_page, content,
            samples=(package.get("body_composition") or {}).get("exemplars", ()),
        ),
        "diagram": {
            "components": components,
            "rule": "Keep groups, connector direction and hierarchy. Reuse observed shapes for like roles.",
        },
        "brand": brand, "local_style": local,
        "background": {key: background[key] for key in ("tone", "mean_color")},
        "fonts": {family: sorted(weights) for family, weights in faces.items()},
        "colors": {key: colors[key] for key in ("fill", "stroke", "text_color", "accent") if key in colors},
        "narrative": {
            "frame_fields": sorted(visible.intersection(("title", "lead", "kicker", "takeaway"))),
            "governing": "Main claim. Infer its function from meaning, never vertical position.",
            "lead": "Opening context or thesis. Omit if absent or frame-rendered.",
            "takeaway": "Closing implication. Keep distinct from the lead and omit if already framed or absent.",
        },
        "table": {
            "colors": {key: table[key] for key in ("header_fill", "body_fill", "band_fill",
                                                  "row_header_fill", "rule_color") if table.get(key)},
            "rule": "Preserve every cell, merge and unit. Use aligned columns and contrasting headers.",
        },
        "chart": {
            "observed_types": charts,
            "series_colors": list(dict.fromkeys(colors.get("accent", []) + colors.get("fill", []))),
            "rule": "Keep chart type, series order, values, labels and units. Use consistent series colors.",
        },
    }
