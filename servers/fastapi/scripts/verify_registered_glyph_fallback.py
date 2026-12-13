"""Offline source coverage/consumer seam; no provider, database, browser or Office."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / "vendor" / "slide_master"))

from lxml import etree
from models.svg_template_frame import SvgTemplateFontManifest
from services.svg_templates.frame_fonts import font_validation_scope, verify_font_text
from services.svg_templates.glyph_fallback import (
    KEY, _texts, bind_source_glyph_fallback, checked_superset,
    effective_template_font_manifest, materialize_body_fallbacks,
)
from services.svg_templates.selection_material import _remember
from services.svg_renderer import _template_manifest_materials, template_manifest_font_css
from services.svg_pptx_font_embedding import project_office_svg_text

NS = "{http://www.w3.org/2000/svg}"


def rejects(action, code):
    try:
        action()
    except ValueError as error:
        assert code in str(error), type(error).__name__
    else:
        raise AssertionError("negative_not_rejected:" + code)


def main(directory):
    def read(name):
        return json.loads((directory / name).read_text(encoding="utf-8-sig"))
    captured = read("ax-actual-job-snapshot.json")
    source = read("ax-admitted-source-manifest.json")
    material = read("cj-resolved-selection-material.json")
    snapshot = deepcopy(captured["request_payload"]["_internal_svg_style_snapshot"])
    selection_before = deepcopy(snapshot["svg_template"])
    material_before = deepcopy(material)
    _remember(snapshot["svg_template"]["material_key"], material["package"], material["adaptations"])
    primary = SvgTemplateFontManifest.model_validate(material["package"]["font_manifest"])
    bind_source_glyph_fallback(snapshot, source)
    assert KEY in snapshot
    effective = effective_template_font_manifest(snapshot)
    assert snapshot["svg_template"] == selection_before and material == material_before
    assert effective["digest"] != primary.digest
    # Replays consume frozen bytes; no new installed-font discovery is needed.
    import services.svg_templates.glyph_fallback as fallback
    original_candidates = fallback._candidates
    def no_discovery(*_):
        raise AssertionError("replay_discovered_fonts")
    fallback._candidates = no_discovery
    assert effective_template_font_manifest(snapshot) == effective
    fallback._candidates = original_candidates
    face = next(a for a in primary.assets if a.weight == 400)
    rejects(lambda: verify_font_text(face, "\u321c"), "svg_template_font_glyph_missing")
    negatives, pages, fallback_pages = 1, 0, []
    for page_index, unit in enumerate(source["units"]):
        text = "".join(_texts(unit["blocks"]))
        for asset in primary.assets:
            root = etree.Element(NS + "svg")
            node = etree.SubElement(root, NS + "text", {"font-family": asset.family,
                "font-weight": str(asset.weight), "x": "10", "y": "30", "font-size": "20"})
            node.text = text
            materialize_body_fallbacks(root, primary, effective)
            assert "".join(node.itertext()) == text
            if len(node) and page_index + 1 not in fallback_pages:
                fallback_pages.append(page_index + 1)
            value = etree.tostring(root, encoding="unicode")
            _template_manifest_materials(effective, value)
            before = etree.tostring(root)
            materialize_body_fallbacks(root, primary, effective)
            assert etree.tostring(root) == before
        pages += 1

    # Mixed inherited runs and tails retain every source codepoint and position.
    root = etree.Element(NS + "svg")
    node = etree.SubElement(root, NS + "text", {"font-family": face.family,
        "font-weight": str(face.weight), "x": "10", "y": "30", "font-size": "20"})
    node.text = "A\u321cB"
    child = etree.SubElement(node, NS + "tspan", {"x": "50", "dy": "20"})
    child.text, child.tail = "C\u321cD", "E\u321cF"
    original_text = "".join(node.itertext())
    materialize_body_fallbacks(root, primary, effective)
    assert "".join(node.itertext()) == original_text and child.get("x") == "50" and child.get("dy") == "20"
    svg = etree.tostring(root, encoding="unicode")
    assert "@font-face" in template_manifest_font_css(effective, svg)
    _template_manifest_materials(effective, project_office_svg_text(svg, effective))
    missing = etree.fromstring(svg)
    missing[0].text = "\U0010ffff"
    rejects(lambda: materialize_body_fallbacks(missing, primary, effective), "svg_template_font_glyph_missing")
    negatives += 1
    forged = etree.fromstring(svg)
    forged[0][0].text = "A"
    rejects(lambda: materialize_body_fallbacks(forged, primary, effective), "svg_template_fallback_covered_text_changed")
    negatives += 1
    broken = deepcopy(snapshot)
    broken[KEY]["base_manifest_digest"] = "sha256:" + "0" * 64
    rejects(lambda: effective_template_font_manifest(broken), "svg_template_fallback_binding_mismatch")
    negatives += 1
    broken = deepcopy(effective)
    broken["assets"][0]["data_base64"] = "AAAA"
    rejects(lambda: checked_superset(primary, broken), "svg_template_font_manifest_digest_mismatch")
    negatives += 1

    # Actual failed provider bodies now compose with the untouched native frame.
    from services.svg_templates.generation import compose_template_page, context_frame
    from services.svg_templates.frame_composition import render_frame_groups
    from services.svg_templates.frame_attestation import template_furniture_receipt, rebind_template_furniture_font_manifest
    from services.svg_templates.frame_native_text import NativeFixedTextExport
    row = next(row for row in read("ax-live-checkpoints.json") if row["slide_index"] == 7)
    checkpoint, attempts = row["svg_checkpoint"], 0
    context = checkpoint["svg_template_page"]
    frame = context_frame(snapshot, context)
    fixed_before = tuple(etree.tostring(g) for g in render_frame_groups(frame, dynamic_values=context["dynamic_values"]))
    for attempt in checkpoint["attempts"]:
        raw = attempt.get("raw_response", "")
        from services.svg_author_output_view import parse_author_response
        body_root, _ = parse_author_response(raw, view=None, source_facts=None)
        body = ET.tostring(body_root, encoding="unicode")
        slots = {n.get("href"): {"required": True} for n in body_root.iter()
                 if n.tag.rsplit("}", 1)[-1] == "image" and n.get("href", "").startswith("source-slot-")}
        final = compose_template_page(snapshot, body, context, source_manifest=slots)
        final_root = ET.fromstring(final)
        actual_body = next(n for n in final_root if n.get("id") == "svg-system-template-body")
        def text_values(root):
            return ["".join(n.itertext()) for n in root.iter() if n.tag == NS + "text"]
        assert text_values(actual_body) == text_values(body_root)
        _template_manifest_materials(effective, final)
        assert compose_template_page(snapshot, final, context, source_manifest=slots, allow_existing=True)
        assert fixed_before == tuple(etree.tostring(g) for g in render_frame_groups(frame, dynamic_values=context["dynamic_values"]))
        attempts += 1

    # Direct converter seam proves editable DrawingML keeps the character and face.
    from svg_to_pptx.drawingml.elements import convert_text
    from svg_to_pptx.drawingml.context import ConvertContext
    simple = etree.Element(NS + "svg")
    simple_text = etree.SubElement(simple, NS + "text", {"x": "10", "y": "30", "font-size": "20",
        "font-family": face.family, "font-weight": str(face.weight)})
    simple_text.text = "A\u321cB"
    materialize_body_fallbacks(simple, primary, effective)
    projected = project_office_svg_text(etree.tostring(simple, encoding="unicode"), effective)
    result = convert_text(ET.fromstring(projected)[0], ConvertContext())
    drawing = ET.fromstring('<root xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">' + result.xml + '</root>')
    runs = drawing.findall(".//{http://schemas.openxmlformats.org/drawingml/2006/main}r")
    assert "".join(n.text or "" for n in drawing.iter("{http://schemas.openxmlformats.org/drawingml/2006/main}t")) == "A\u321cB"
    fallback_runs = [r for r in runs if r.find("{http://schemas.openxmlformats.org/drawingml/2006/main}t").text == "\u321c"]
    assert len(fallback_runs) == 1
    fallback_face = simple_text[0].get("font-family")
    assert fallback_runs[0].find("{http://schemas.openxmlformats.org/drawingml/2006/main}rPr/{http://schemas.openxmlformats.org/drawingml/2006/main}latin").get("typeface") == fallback_face
    # Native font rebinding uses a no-image body. Source-slot transport requires
    # the runtime owner's artifact resolution and is not stubbed in this seam.
    simple.set("width", str(frame.source_canvas.width_px))
    simple.set("height", str(frame.source_canvas.height_px))
    simple.set("viewBox", f"0 0 {frame.source_canvas.width_px} {frame.source_canvas.height_px}")
    simple_text.set("fill", "#000000")
    final = compose_template_page(snapshot, etree.tostring(simple, encoding="unicode"), context)
    receipt = template_furniture_receipt(final, snapshot, width=frame.source_canvas.width_px,
        height=frame.source_canvas.height_px, index=7, count=37, page_context=context)
    rebound = rebind_template_furniture_font_manifest(final, snapshot, receipt, effective)
    NativeFixedTextExport([final], [rebound], frame.source_canvas, SvgTemplateFontManifest.model_validate(effective))
    return {"status": "passed", "source_pages": pages, "primary_faces": len(primary.assets),
        "fallback_pages": fallback_pages, "failed_provider_bodies_composed": attempts,
        "negative_cases": negatives, "unicode_and_primary_text_preserved": True,
        "template_package_and_native_frame_unchanged": True, "frozen_replay_without_discovery": True,
        "renderer_css_and_native_export_manifest_checked": True, "editable_drawingml_run_checked": True,
        "fallback_faces": [{k: a[k] for k in ("family", "weight", "digest")} for a in snapshot[KEY]["manifest"]["assets"]],
        "runtime_server_browser_office_jobs": False,
        "gaps": ["No actual 37-page service rerun, browser capture, full PPTX export or Office readback."]}


if __name__ == "__main__":
    directory = Path(sys.argv[1])
    with font_validation_scope():
        result = main(directory)
    (directory / "registered-glyph-fallback-check.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps({key: result[key] for key in ("status", "source_pages", "fallback_pages", "negative_cases")}))
