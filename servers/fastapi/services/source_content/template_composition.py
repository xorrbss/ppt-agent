"""Keep source witnesses intact beneath a separately verified registered frame."""
from __future__ import annotations

from copy import deepcopy
import xml.etree.ElementTree as ET
import math
import re

from services.svg_contract import source_digest
from services.source_content.digests import digest_json

VERSION = "svg-source-template-composition/v1"
KEY = "template_composition"
FRAME_CONTENT = "source_frame_content"


def source_frame_content(manifest, page_index, snapshot, context):
    """Freeze admitted frame evidence; this never changes source obligations."""
    if not context.get("source_header_bindings"):
        return None
    from services.svg_templates.generation import context_frame

    proof = dict(version="svg-source-frame-content/v1", style_digest=snapshot["digest"],
        source_template_binding=deepcopy(snapshot.get("source_template_binding")),
        page_evidence=deepcopy(snapshot.get("source_template_page_evidence")),
        page_context=deepcopy(context), frame=context_frame(snapshot, context).model_dump(mode="json"))
    proof["digest"] = digest_json(proof)
    verify_source_frame_content(proof, manifest, page_index, style_digest=snapshot["digest"])
    return proof


def _visible_frame_text(root, node_id, frame):
    """Accept only painted, on-canvas text, never metadata or hidden descendants."""
    nodes = [node for node in root.iter() if node.get("id") == node_id]
    if len(nodes) != 1:
        raise ValueError("svg_source_frame_text_missing")
    node = nodes[0]
    parents = {child: parent for parent in root.iter() for child in parent}
    texts = [item for item in node.iter() if item.tag.rsplit("}", 1)[-1] == "text"]
    if not texts or any(item.tag.rsplit("}", 1)[-1] not in {"g", "text", "tspan"} for item in node.iter()):
        raise ValueError("svg_source_frame_text_hidden")
    for item in node.iter():
        current = item
        while current is not None:
            if (any(key in current.attrib for key in ("style", "transform", "clip-path", "mask", "filter"))
                    or current.get("display", "inline") == "none"
                    or current.get("visibility", "visible") != "visible"
                    or any(not math.isfinite(float(current.get(key, "1"))) or float(current.get(key, "1")) <= 0
                           for key in ("opacity", "fill-opacity"))
                    or current.get("fill", "black").lower() in {"none", "transparent"}):
                raise ValueError("svg_source_frame_text_hidden")
            current = parents.get(current)
        if item.tag.rsplit("}", 1)[-1] in {"text", "tspan"}:
            value = item.text or ""
            if value != value.strip() or "  " in value or any(char in value for char in "\t\r\n"):
                current = item
                while current is not None and "{http://www.w3.org/XML/1998/namespace}space" not in current.attrib:
                    current = parents.get(current)
                if current is None or current.get("{http://www.w3.org/XML/1998/namespace}space") != "preserve":
                    raise ValueError("svg_source_frame_text_hidden")
            for key, limit in (("x", frame.source_canvas.width_px), ("y", frame.source_canvas.height_px)):
                if key in item.attrib and not 0 <= float(item.get(key)) <= limit:
                    raise ValueError("svg_source_frame_text_hidden")
            if "font-size" in item.attrib and not float(item.get("font-size")) > 0:
                raise ValueError("svg_source_frame_text_hidden")
    return "".join("".join(text.itertext()) for text in texts)


def _rendered_text_boxes(node, frame):
    """Conservative painted-run bounds, rather than the reserved text region.

    Unknown positioning stays unproven: callers retain the original element
    bounds. Only the rendered tree and its frozen font bytes supply geometry.
    """
    from io import BytesIO
    from PIL import ImageFont
    from services.svg_templates.frame_fonts import font_asset_for, verify_font_text, verify_font_asset

    if node is None:
        return None
    parents = {child: parent for parent in node.iter() for child in parent}
    boxes = []

    def inherited(item, key, default=None):
        while item is not None:
            if key in item.attrib:
                return item.get(key)
            item = parents.get(item)
        return default

    try:
        for item in node.iter():
            if (item.tag.rsplit("}", 1)[-1] not in {"g", "text", "tspan"}
                    or any(key in item.attrib for key in ("transform", "style", "filter", "clip-path", "mask", "textLength", "lengthAdjust",
                        "rotate", "writing-mode", "direction", "unicode-bidi", "dominant-baseline", "baseline-shift",
                        "alignment-baseline", "word-spacing", "font-style", "font-stretch", "font-variant",
                        "font-feature-settings", "font-variation-settings", "font-kerning"))
                    or item.get("text-anchor", "start") != "start"
                    or item.get("stroke", "none") != "none"):
                return None
        for text in (item for item in node.iter() if item.tag.rsplit("}", 1)[-1] == "text"):
            if any(child.tag.rsplit("}", 1)[-1] != "tspan" or len(child) or child.tail for child in text):
                return None
            x, y = float(text.get("x")), float(text.get("y"))
            previous_text = False
            for run in (text, *text):
                if previous_text and "x" not in run.attrib:
                    return None  # Cross-run shaping/kerning is not independently positioned.
                x, y = float(run.get("x", x)), float(run.get("y", y))
                x += float(run.get("dx", "0")); y += float(run.get("dy", "0"))
                value = run.text or ""
                if not value:
                    continue
                # Collapse-sensitive whitespace and unhandled bidi runs must
                # not be used to prove separation from later paint.
                import unicodedata
                if (any(char in value for char in "\n\r\t")
                        or any(unicodedata.bidirectional(char) in {"R", "AL", "AN", "RLE", "RLO", "LRE", "LRO", "PDF", "LRI", "RLI", "FSI", "PDI"} for char in value)
                        or (value != value.strip() or "  " in value)
                        and inherited(run, "{http://www.w3.org/XML/1998/namespace}space") != "preserve"):
                    return None
                size = float(inherited(run, "font-size"))
                spacing = float(inherited(run, "letter-spacing", "0"))
                weight = inherited(run, "font-weight", "400")
                weight = {"normal": "400", "bold": "700"}.get(weight, weight)
                asset = font_asset_for(frame.font_manifest, inherited(run, "font-family"), int(weight))
                verify_font_text(asset, value)
                face = ImageFont.truetype(BytesIO(verify_font_asset(asset)), max(1, round(size * 4)),
                                          index=asset.collection_index)
                scale = size / face.size
                advance = face.getlength(value) * scale
                ascent, descent = (part * scale for part in face.getmetrics())
                left, top, right, bottom = (part * scale for part in face.getbbox(value, anchor="ls"))
                # This is an envelope, not an asserted cluster advance: the
                # number of spacing boundaries cannot exceed UTF-16 units.
                # Include unligated/unkerned metrics when spacing is present.
                # BASIC already uses that layout; feature switches need RAQM.
                if spacing and face.layout_engine == ImageFont.Layout.RAQM:
                    unspaced = face.getbbox(value, anchor="ls", features=["-liga", "-clig", "-kern"])
                    left, top = min(left, unspaced[0] * scale), min(top, unspaced[1] * scale)
                    right, bottom = max(right, unspaced[2] * scale), max(bottom, unspaced[3] * scale)
                    advance = max(advance, face.getlength(value, features=["-liga", "-clig", "-kern"]) * scale)
                spread = abs(spacing) * len(value.encode("utf-16-le")) / 2
                bounds = (x + min(0, left) - spread - .5, y + min(-ascent, top) - .5,
                          x + max(advance, right) + spread + .5,
                          y + max(descent, bottom) + .5)
                if not all(math.isfinite(part) for part in (*bounds, size, spacing)) or size <= 0:
                    return None
                if value.strip():
                    boxes.append(bounds)
                previous_text = True
        return boxes
    except (ValueError, TypeError, OSError):
        return None


def numbered_title_candidate(frame, page):
    """Use only one standalone title slot, never displace a native number field."""
    from services.svg_templates.header_fields import field_dependencies

    fields = page["source_fields"]
    if not {"section_number", "title"} <= fields.keys():
        return None
    number = fields["section_number"]["text"]
    title = fields["title"]["text"]
    if (not re.fullmatch(r"\d+(?:\.\d+)*[.)]?", number)
            or number.rstrip(".)") != page["section_number"]
            or not title.strip() or title != page["title"]):
        return None
    slot = None
    for element in frame.elements:
        keys = (field_dependencies(element.header_field) if element.header_field is not None
                else {element.dynamic_key})
        if "section_number" in keys:
            return None
        if "title" in keys:
            if (slot is not None or keys != {"title"} or element.dynamic_key != "title"
                    or element.layer != "foreground"):
                return None
            slot = element
    if slot is None:
        return None
    return slot, f"{number} {title}"


def numbered_title_bindings(frame, page, values, rendered, candidate):
    slot, heading = candidate
    node_id = ET.fromstring(slot.svg).get("id")
    if (not node_id or values.get("title") != heading or values.get("section_number") != page["section_number"]
            or _visible_frame_text(rendered, node_id, frame) != heading):
        return []
    return [{**page["source_fields"][key], "field_key": "title", "element_id": slot.element_id}
            for key in ("section_number", "title")]


def verify_source_frame_content(proof, manifest, page_index, *, style_digest, final_svg=None):
    """Replay the frozen frame and prove exact canonical source text is visible."""
    if proof is None:
        return set()
    from models.svg_template_frame import SvgTemplateFrame
    from services.svg_templates.frame_composition import render_frame_svg
    from services.svg_templates.header_fields import field_dependencies

    if (not isinstance(proof, dict) or proof.get("version") != "svg-source-frame-content/v1"
            or proof.get("style_digest") != style_digest
            or proof.get("digest") != digest_json({k: v for k, v in proof.items() if k != "digest"})):
        raise ValueError("svg_source_frame_content_invalid")
    evidence, binding, context = (proof.get(key) for key in ("page_evidence", "source_template_binding", "page_context"))
    if (not all(isinstance(value, dict) for value in (evidence, binding, context))
            or evidence.get("schema_version") != "source-template-page-evidence/v1"
            or evidence.get("digest") != digest_json({k: v for k, v in evidence.items() if k != "digest"})
            or evidence.get("manifest_digest") != manifest.manifest_digest
            or binding.get("version") != "svg-source-registered-template/v1"
            or binding.get("manifestDigest") != manifest.manifest_digest
            or binding.get("sourceDigest") != manifest.source_digest
            or binding.get("pageIds") != [page.source_unit_id for page in manifest.units]
            or len(evidence.get("pages", [])) != len(manifest.units)
            or context.get("page_index") != page_index or context.get("page_count") != len(manifest.units)
            or context.get("digest") != digest_json({k: v for k, v in context.items() if k != "digest"})):
        raise ValueError("svg_source_frame_page_mismatch")
    page = manifest.units[page_index]
    page_evidence = evidence["pages"][page_index]
    frame = SvgTemplateFrame.model_validate(proof["frame"])
    if (page_evidence.get("source_unit_id") != page.source_unit_id
            or context.get("source_page_evidence_digest") != digest_json(page_evidence)
            or context.get("content_digest") != page_evidence.get("content_digest")
            or context.get("frame_id") != frame.frame_id or context.get("frame_digest") != frame.digest):
        raise ValueError("svg_source_frame_page_mismatch")
    rendered = ET.fromstring(render_frame_svg(frame, dynamic_values=context["dynamic_values"]))
    final = ET.fromstring(final_svg) if final_svg is not None else rendered
    blocks = {block.source_block_id: block for block in page.blocks}
    accounted = set()
    grouped = []
    if context.get("source_heading_policy") == "numbered-title-v1":
        candidate = numbered_title_candidate(frame, page_evidence)
        if candidate:
            grouped = numbered_title_bindings(frame, page_evidence, context["dynamic_values"], rendered, candidate)
        if not grouped or any(item not in context["source_header_bindings"] for item in grouped):
            raise ValueError("svg_source_frame_source_mismatch")
    for record in context.get("source_header_bindings", []):
        ids, text = record.get("source_block_ids"), record.get("text")
        if (not isinstance(ids, list) or len(ids) != 1 or ids[0] in accounted
                or ids[0] not in blocks or blocks[ids[0]].kind != "text"
                or sum(block.source_block_id == ids[0] for block in page.blocks) != 1
                or not isinstance(text, str) or not text.strip() or blocks[ids[0]].payload.get("text") != text):
            raise ValueError("svg_source_frame_source_mismatch")
        sources = [key for key, value in page_evidence.get("source_fields", {}).items()
                   if value == {"source_block_ids": ids, "text": text}]
        elements = [item for item in frame.elements if item.element_id == record.get("element_id")]
        if len(sources) != 1 or len(elements) != 1:
            raise ValueError("svg_source_frame_source_mismatch")
        element = elements[0]
        dependencies = (field_dependencies(element.header_field) if element.header_field is not None
                        else {element.dynamic_key} if element.dynamic_key else set())
        keys = {"chapter_title", "breadcrumb"} if sources[0] == "section_label" else {sources[0]}
        values = context["dynamic_values"]
        if (element.layer != "foreground" or record.get("field_key") != element.dynamic_key
                or not dependencies or any(not str(values.get(key, "")).strip() for key in dependencies)
                or (record not in grouped and not any(values.get(key) == text for key in dependencies & keys))):
            raise ValueError("svg_source_frame_source_mismatch")
        node_id = ET.fromstring(element.svg).get("id")
        expected_text = _visible_frame_text(rendered, node_id, frame)
        if text not in expected_text or _visible_frame_text(final, node_id, frame) != expected_text:
            raise ValueError("svg_source_frame_text_mismatch")
        # Registration bounds reserve space; dynamic fitting/wrapping determines
        # where text actually paints. A reserved-region overlap alone is not
        # occlusion. Unsupported paint keeps the conservative original bounds.
        rendered_nodes = {item.get("id"): item for item in rendered.iter() if item.get("id")}
        def paint_boxes(item):
            boxes = _rendered_text_boxes(rendered_nodes.get(ET.fromstring(item.svg).get("id")), frame)
            box = item.bounds
            return boxes if boxes is not None else [(box.x, box.y, box.x + box.width, box.y + box.height)]
        source_boxes = paint_boxes(element)
        for later in frame.elements[frame.elements.index(element) + 1:]:
            if later.layer == "foreground" and any(
                    min(a[2], b[2]) > max(a[0], b[0]) and min(a[3], b[3]) > max(a[1], b[1])
                    for a in source_boxes for b in paint_boxes(later)):
                raise ValueError("svg_source_frame_text_occluded")
        accounted.update(ids)
    if not accounted:
        raise ValueError("svg_source_frame_content_empty")
    return accounted


def replay_source_frame_content(manifest, page_index, snapshot, outline):
    """Recovery derives the same proof from admission, never from author metadata."""
    if snapshot.get("source_template_page_evidence") is None:
        return None
    from services.svg_templates.generation import template_page_context

    slide = outline["slides"][page_index]
    context = template_page_context(snapshot, page_index, len(manifest.units), slide["content"],
                                    slide.get("page_role") or "content", chapter=slide.get("chapter"))
    return source_frame_content(manifest, page_index, snapshot, context)


def compose_source_template(svg, receipt, manifest, page_index, *, snapshot, context,
                            source_manifest=None, allow_existing=False, _validated_pages=None):
    from services.svg_source_layout import verify_source_receipt
    from services.svg_templates.generation import compose_template_page, context_frame

    verify_source_receipt(svg, receipt, manifest, page_index, _validated_pages=_validated_pages)
    from services.svg_templates.source_brand import check_footer_pin
    check_footer_pin(snapshot, page_index, receipt)
    from services.source_content.retention import retention_policy
    if (receipt.get("source_content_retention") or {}).get("policy") != retention_policy(snapshot):
        raise ValueError("svg_source_retention_pin_mismatch")
    if receipt.get(FRAME_CONTENT) is not None and receipt[FRAME_CONTENT] != source_frame_content(
            manifest, page_index, snapshot, context):
        raise ValueError("svg_source_frame_admission_mismatch")
    body_proof = ({"source_body_proof": (manifest, page_index, receipt)}
                  if receipt.get(FRAME_CONTENT) is not None else {})
    if receipt.get(KEY):
        if not allow_existing:
            raise ValueError("svg_source_template_already_composed")
        compose_template_page(snapshot, svg, context, source_manifest=source_manifest,
                              allow_existing=True, **body_proof)
        return svg, deepcopy(receipt)
    if receipt.get("common_header_composition"):
        raise ValueError("svg_source_template_header_conflict")
    final = compose_template_page(snapshot, svg, context, source_manifest=source_manifest, **body_proof)
    from services.svg_templates.glyph_fallback import effective_template_font_manifest
    composed = {**deepcopy(receipt), "svg_digest": source_digest(final), "rendering_verified": False,
        KEY: {"version": VERSION, "body_svg": svg, "body_receipt": deepcopy(receipt),
              "body_svg_digest": source_digest(svg),
              "frame": context_frame(snapshot, context).model_dump(mode="json"),
              "dynamic_values": deepcopy(context["dynamic_values"]),
              "page_context_digest": context["digest"]}}
    if snapshot.get("template_glyph_fallback"):
        composed[KEY]["body_font_manifest"] = effective_template_font_manifest(snapshot)
    verify_source_template(final, composed, manifest, page_index, _validated_pages=_validated_pages)
    return final, composed


def verify_source_template(svg, receipt, manifest, page_index, *, _validated_pages=None):
    from models.svg_template_frame import SvgTemplateFrame
    from services.svg_source_layout import verify_source_receipt
    from services.svg_templates.frame_composition import compose_frame_svg

    envelope = receipt.get(KEY)
    if (not isinstance(envelope, dict) or envelope.get("version") != VERSION
            or not isinstance(envelope.get("body_svg"), str)
            or not isinstance(envelope.get("body_receipt"), dict)
            or envelope["body_receipt"].get(KEY)
            or envelope["body_receipt"].get("common_header_composition")
            or receipt.get("common_header_composition")
            or envelope.get("body_svg_digest") != source_digest(envelope["body_svg"])
            or receipt.get("svg_digest") != source_digest(svg)):
        raise ValueError("svg_source_template_composition_invalid")
    original = envelope["body_receipt"]
    if (original.get("source_authoring_contract") != {"version": "svg-source-whole-page/v1"}
            or any(receipt.get(key) != value for key, value in original.items()
                   if key not in {"svg_digest", "rendering_verified"})):
        raise ValueError("svg_source_template_receipt_changed")
    verify_source_receipt(envelope["body_svg"], original, manifest, page_index,
                          _validated_pages=_validated_pages)
    slots = {item["slot_id"]: {"required": True} for item in original["bindings"]
             if item.get("kind") == "image"}
    from services.svg_templates.source_brand import verify_footer_frame
    frame = SvgTemplateFrame.model_validate(envelope["frame"])
    verify_footer_frame(original, frame)
    expected = compose_frame_svg(frame,
        envelope["body_svg"], dynamic_values=envelope["dynamic_values"], source_manifest=slots,
        body_font_manifest=envelope.get("body_font_manifest"),
        preserve_source_body=True,
        **({"source_body_proof": (manifest, page_index, original)} if original.get(FRAME_CONTENT) is not None else {}))
    def structure(node):
        return (node.tag, sorted(node.attrib.items()), node.text or "", node.tail or "",
                tuple(structure(child) for child in node))
    if structure(ET.fromstring(svg)) != structure(ET.fromstring(expected)):
        raise ValueError("svg_source_template_body_or_frame_changed")
    proof = original.get(FRAME_CONTENT)
    if proof is not None:
        if (proof["frame"] != envelope["frame"]
                or proof["page_context"]["dynamic_values"] != envelope["dynamic_values"]
                or proof["page_context"]["digest"] != envelope["page_context_digest"]):
            raise ValueError("svg_source_frame_admission_mismatch")
        verify_source_frame_content(proof, manifest, page_index,
                                    style_digest=receipt["style_digest"], final_svg=svg)
    return True
