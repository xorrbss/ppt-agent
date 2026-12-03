"""Keep source witnesses intact beneath a separately verified registered frame."""
from __future__ import annotations

from copy import deepcopy
import xml.etree.ElementTree as ET

from services.svg_contract import source_digest

VERSION = "svg-source-template-composition/v1"
KEY = "template_composition"


def compose_source_template(svg, receipt, manifest, page_index, *, snapshot, context,
                            source_manifest=None, allow_existing=False, _validated_pages=None):
    from services.svg_source_layout import verify_source_receipt
    from services.svg_templates.generation import compose_template_page, context_frame

    verify_source_receipt(svg, receipt, manifest, page_index, _validated_pages=_validated_pages)
    from services.source_content.retention import retention_policy
    if (receipt.get("source_content_retention") or {}).get("policy") != retention_policy(snapshot):
        raise ValueError("svg_source_retention_pin_mismatch")
    if receipt.get(KEY):
        if not allow_existing:
            raise ValueError("svg_source_template_already_composed")
        compose_template_page(snapshot, svg, context, source_manifest=source_manifest, allow_existing=True)
        return svg, deepcopy(receipt)
    if receipt.get("common_header_composition"):
        raise ValueError("svg_source_template_header_conflict")
    final = compose_template_page(snapshot, svg, context, source_manifest=source_manifest)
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
    expected = compose_frame_svg(SvgTemplateFrame.model_validate(envelope["frame"]),
        envelope["body_svg"], dynamic_values=envelope["dynamic_values"], source_manifest=slots,
        body_font_manifest=envelope.get("body_font_manifest"),
        preserve_source_body=True)
    def structure(node):
        return (node.tag, sorted(node.attrib.items()), node.text or "", node.tail or "",
                tuple(structure(child) for child in node))
    if structure(ET.fromstring(svg)) != structure(ET.fromstring(expected)):
        raise ValueError("svg_source_template_body_or_frame_changed")
    return True
