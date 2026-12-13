"""Template-frame branch of the existing system-furniture attestation gate."""
from __future__ import annotations

from copy import deepcopy
import xml.etree.ElementTree as ET

from lxml import etree

from services.svg_templates.frame_composition import BACKGROUND_ID, FOREGROUND_ID, render_frame_groups, trusted_frame_images
from services.svg_templates.frame_fonts import artifact_digest


def _structure(node):
    return (node.tag, sorted(node.attrib.items()), node.text or "", tuple(_structure(child) for child in node))


def template_furniture_receipt(svg, snapshot, *, width, height, index, count, page_context):
    from services.svg_contract import source_digest
    from utils.hashing import canonical_json_digest
    if not page_context:
        raise ValueError("svg_template_page_context_missing")
    from services.svg_templates.generation import context_frame
    frame = context_frame(snapshot, {"page_index": index, "page_count": count, **page_context})
    if (page_context.get("frame_id") != frame.frame_id
            or page_context.get("frame_digest") != frame.digest
            or page_context.get("page_index") != index or page_context.get("page_count") != count
            or page_context.get("digest") != canonical_json_digest({k: v for k, v in page_context.items() if k != "digest"})
            or frame.source_canvas.width_px != width or frame.source_canvas.height_px != height):
        raise ValueError("svg_template_page_context_mismatch")
    expected = [ET.fromstring(etree.tostring(group)) for group in render_frame_groups(
        frame, dynamic_values=page_context.get("dynamic_values", {}))]
    root = ET.fromstring(svg)
    groups = []
    for candidate in expected:
        matches = [node for node in root.iter() if node.get("id") == candidate.get("id")]
        if len(matches) != 1 or matches[0] not in list(root) or _structure(matches[0]) != _structure(candidate):
            raise ValueError("svg_template_furniture_mismatch")
        groups.append(matches[0])
    binding = {"schema_version": "svg-template-furniture/v1", "frame_digest": frame.digest,
               "font_manifest_digest": frame.font_manifest.digest,
               "page_context": deepcopy(page_context),
               "groups": [ET.tostring(group, encoding="unicode") for group in expected]}
    if frame.schema_version in {"svg-template-frame/v2", "svg-template-frame/v3"}:
        from services.svg_templates.frame_native_text import native_frame_mapping, validate_mapping
        mapping = native_frame_mapping(frame)
        validate_mapping(root, mapping, frame.source_canvas, frame.font_manifest)
        binding.update(schema_version="svg-template-furniture/v2", compiler_version="ooxml-frame/2", native_fixed_text=mapping)
        dynamic = {}
        for element in frame.elements:
            if element.dynamic_key is None:
                continue
            nodes = [node for group in groups for node in group.iter() if node.get("id") == element.element_id]
            if len(nodes) != 1 or element.native_fixed_text is not None:
                raise ValueError("svg_template_native_layout_binding_mismatch")
            dynamic[element.element_id] = {
                "key": element.dynamic_key, "source_part": element.source_part,
                "source_shape_id": element.source_shape_id, "source_xml_digest": element.source_xml_digest,
                "text_ids": [node.get("id") for node in nodes[0].iter() if node.tag == "{http://www.w3.org/2000/svg}text"]}
        if dynamic:
            binding["dynamic_text_elements"] = dynamic
        if frame.schema_version.endswith("/v3"):
            from services.svg_templates.frame_glyphs import validate_frame_glyph_authority
            authority = validate_frame_glyph_authority(frame)
            binding.update(schema_version="svg-template-furniture/v3", compiler_version="ooxml-frame/3",
                           fixed_glyph_preview_digest=authority.authority_digest)
    binding["binding_digest"] = artifact_digest(binding)
    return {"version": "svg-system-furniture/v1", "svg_digest": source_digest(svg),
            "canvas": {"width": width, "height": height}, "digest": frame.digest,
            "master_digest": None, "generated_template_frame": binding,
            "element_ids": [node.get("id") for group in groups for node in group.iter()],
            "images": trusted_frame_images(frame)}


def rebind_template_furniture_font_manifest(svg, snapshot, receipt, export_manifest, *, source_image_manifest=None):
    """Seal native furniture against a byte-identical superset of its frame's fonts.

    The sealing caller must first compare the stored receipt with the authoritative
    receipt reconstructed from the original frame. Stored page evidence is never changed.
    """
    from models.svg_template_frame import SvgTemplateFontManifest
    from services.svg_master_furniture import attested_svg_furniture
    from services.svg_templates.frame_fonts import resolve_font_manifest
    from services.svg_templates.frame_native_text import validate_mapping
    from services.svg_templates.generation import context_frame

    binding = receipt.get("generated_template_frame") or {}
    if binding.get("schema_version") not in {"svg-template-furniture/v2", "svg-template-furniture/v3"}:
        return receipt
    frame = context_frame(snapshot, binding.get("page_context") or {})
    source_manifest = frame.font_manifest
    target = SvgTemplateFontManifest.model_validate(export_manifest)
    resolve_font_manifest(source_manifest)
    resolve_font_manifest(target)
    if (binding.get("frame_digest") != frame.digest
            or binding.get("font_manifest_digest") != source_manifest.digest):
        raise ValueError("svg_template_export_font_binding_mismatch")
    attested_svg_furniture(svg, receipt, source_manifest=source_image_manifest,
        width=frame.source_canvas.width_px, height=frame.source_canvas.height_px)
    source_assets = {asset.asset_id: asset for asset in source_manifest.assets}
    target_assets = {asset.asset_id: asset for asset in target.assets}
    if (len(source_assets) != len(source_manifest.assets) or len(target_assets) != len(target.assets)
            or any(target_assets.get(identity) != asset for identity, asset in source_assets.items())):
        raise ValueError("svg_template_export_font_binding_mismatch")
    # Added fonts cannot steal an existing family/alias at the same weight.
    for asset in source_manifest.assets:
        for name in (asset.family, *asset.family_aliases):
            original = {item.asset_id for item in source_manifest.assets if item.weight == asset.weight
                        and name.casefold() in {family.casefold() for family in (item.family, *item.family_aliases)}}
            if any(item.asset_id not in original for item in target.assets if item.weight == asset.weight
                   and name.casefold() in {family.casefold() for family in (item.family, *item.family_aliases)}):
                raise ValueError("svg_template_export_font_binding_mismatch")
    mapping = binding.get("native_fixed_text") or {}
    validate_mapping(svg, mapping, frame.source_canvas, source_manifest)
    validate_mapping(svg, mapping, frame.source_canvas, target)
    if source_manifest.digest == target.digest:
        return receipt
    rebound = deepcopy(receipt)
    sealed_binding = rebound["generated_template_frame"]
    sealed_binding["font_manifest_digest"] = target.digest
    sealed_binding["binding_digest"] = artifact_digest({key: value for key, value in sealed_binding.items()
                                                        if key != "binding_digest"})
    attested_svg_furniture(svg, rebound, source_manifest=source_image_manifest,
        width=frame.source_canvas.width_px, height=frame.source_canvas.height_px)
    return rebound


def rebind_template_asset_furniture(asset_bindings, original_receipts, rebound_receipts):
    """Keep the asset copy of a receipt identical to its checked sealed slide copy."""
    if asset_bindings is None:
        return None
    if len(asset_bindings) != len(original_receipts) or len(original_receipts) != len(rebound_receipts):
        raise ValueError("svg_template_export_font_binding_mismatch")
    result = []
    for binding, original, rebound in zip(asset_bindings, original_receipts, rebound_receipts, strict=True):
        if binding is None or binding.get("systemFurniture") is None:
            result.append(binding)
            continue
        if binding["systemFurniture"] != original:
            raise ValueError("svg_template_export_font_binding_mismatch")
        sealed = deepcopy(binding)
        sealed["systemFurniture"] = rebound
        result.append(sealed)
    return result


def validate_template_furniture_binding(root, receipt):
    binding = receipt.get("generated_template_frame", {})
    if (binding.get("schema_version") not in {"svg-template-furniture/v1", "svg-template-furniture/v2", "svg-template-furniture/v3"}
            or binding.get("frame_digest") != receipt.get("digest")
            or artifact_digest({k: v for k, v in binding.items() if k != "binding_digest"}) != binding.get("binding_digest")
            or not binding.get("page_context") or len(binding.get("groups", [])) != 2):
        raise ValueError("svg_template_furniture_binding_mismatch")
    expected_ids = [BACKGROUND_ID, FOREGROUND_ID]
    for xml, group_id in zip(binding["groups"], expected_ids, strict=True):
        from services.source_content.security import secure_xml
        expected = secure_xml(xml.encode(), part_name="template-furniture.svg")
        matches = [node for node in root.iter() if node.get("id") == group_id]
        if (expected.get("id") != group_id or len(matches) != 1 or matches[0] not in list(root)
                or _structure(matches[0]) != _structure(expected)):
            raise ValueError("svg_template_furniture_binding_mismatch")
    owned_text_ids = {node.get("id") for xml in binding["groups"] for node in ET.fromstring(xml).iter()
                      if node.tag == "{http://www.w3.org/2000/svg}text"}
    mapping = binding.get("native_fixed_text")
    if binding["schema_version"].endswith(("/v2", "/v3")):
        from models.svg_template_frame import SvgTemplateNativeFixedText
        from services.svg_templates.frame_native_text import _structure as native_structure
        version = binding["schema_version"].rsplit("/v", 1)[1]
        dynamic = binding.get("dynamic_text_elements", {})
        dynamic_ids = set()
        if not isinstance(dynamic, dict) or version == "3" and dynamic:
            raise ValueError("svg_template_native_layout_binding_mismatch")
        from models.svg_template_frame import HEADER_TEXT_KEYS, OPTIONAL_HEADER_KEYS
        allowed_keys = HEADER_TEXT_KEYS | OPTIONAL_HEADER_KEYS | {"page_number", "section_number"}
        for element_id, metadata in dynamic.items():
            nodes = [node for node in root.iter() if node.get("id") == element_id]
            if (not isinstance(metadata, dict) or set(metadata) != {
                    "key", "source_part", "source_shape_id", "source_xml_digest", "text_ids"}
                    or metadata["key"] not in allowed_keys or len(nodes) != 1
                    or not all(isinstance(metadata[key], str) and metadata[key] for key in (
                        "source_part", "source_shape_id", "source_xml_digest"))
                    or not any(nodes[0] in list(group.iter()) for group in root if group.get("id") in expected_ids)):
                raise ValueError("svg_template_native_layout_binding_mismatch")
            from services.svg_templates.frame_header_typography import dynamic_source_identity, validate_dynamic_element_id
            validate_dynamic_element_id(element_id, dynamic_source_identity(metadata["key"],
                metadata["source_part"], metadata["source_shape_id"], metadata["source_xml_digest"]))
            identities = [node.get("id") for node in nodes[0].iter() if node.tag == "{http://www.w3.org/2000/svg}text"]
            if (metadata["text_ids"] != identities or len(identities) != len(set(identities))
                    or dynamic_ids.intersection(identities)):
                raise ValueError("svg_template_native_layout_binding_mismatch")
            dynamic_ids.update(identities)
        if (binding.get("compiler_version") != "ooxml-frame/" + version
                or not isinstance(mapping, dict) or not (mapping or dynamic)
                or set(mapping) & dynamic_ids or set(mapping) | dynamic_ids != owned_text_ids):
            raise ValueError("svg_template_native_layout_binding_mismatch")
        for identity, value in mapping.items():
            record = SvgTemplateNativeFixedText.model_validate(value)
            matches = [node for node in root.iter() if node.get("id") == identity]
            if (record.svg_text_id != identity or artifact_digest(record) != record.digest or len(matches) != 1
                    or artifact_digest(native_structure(matches[0])) != record.svg_text_digest):
                raise ValueError("svg_template_native_layout_binding_mismatch")
        glyph_digest = binding.get("fixed_glyph_preview_digest")
        if version == "3":
            import re
            if not isinstance(glyph_digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", glyph_digest):
                raise ValueError("svg_template_glyph_binding_mismatch")
        elif glyph_digest is not None:
            raise ValueError("svg_template_glyph_version_mismatch")
    elif mapping is not None or "dynamic_text_elements" in binding:
        raise ValueError("svg_template_native_layout_version_mismatch")
    children = list(root)
    body_indices = [i for i, node in enumerate(children) if node.get("id") == "svg-system-template-body"]
    if (len(body_indices) != 1 or len(children) != 3 or children[0].get("id") != BACKGROUND_ID
            or body_indices[0] != 1 or children[2].get("id") != FOREGROUND_ID):
        raise ValueError("svg_template_furniture_layer_order_invalid")
    return expected_ids


def template_image_manifest(snapshot):
    from models.svg_template_frame import SvgTemplateFrameAdaptation
    from models.svg_template_codec import unpack_adaptation_fonts
    result = {}
    selection = (snapshot or {}).get("svg_template", {})
    if selection.get("mode") != "template-redesign":
        return result
    from services.svg_templates.selection_material import template_adaptations, template_package
    package = template_package(selection)
    for value in template_adaptations(selection).values():
        adaptation = SvgTemplateFrameAdaptation.model_validate(unpack_adaptation_fonts(value, package))
        if artifact_digest(adaptation) != adaptation.digest:
            raise ValueError("svg_template_adaptation_digest_mismatch")
        result.update(trusted_frame_images(adaptation.frame))
    return result
