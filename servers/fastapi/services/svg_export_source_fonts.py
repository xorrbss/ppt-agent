"""Bind frozen export fonts to an independently verified source composition."""
from __future__ import annotations


def verify_source_template_furniture(receipt, furniture):
    from models.svg_template_frame import SvgTemplateFrame
    from services.svg_templates.frame_native_text import native_frame_mapping

    # The caller still verifies the complete source receipt and canonical SVG.
    # Export never rewrites that receipt to accommodate a different font set.
    envelope = (receipt or {}).get("template_composition")
    binding = (furniture or {}).get("generated_template_frame") or {}
    if not isinstance(envelope, dict):
        raise ValueError("svg_source_export_template_font_binding_mismatch")
    frame = SvgTemplateFrame.model_validate(envelope["frame"])
    page = binding.get("page_context") or {}
    if (binding.get("frame_digest") != frame.digest
            or page.get("digest") != envelope.get("page_context_digest")
            or page.get("dynamic_values") != envelope.get("dynamic_values")
            or (frame.schema_version in {"svg-template-frame/v2", "svg-template-frame/v3"}
                and binding.get("native_fixed_text") != native_frame_mapping(frame))):
        raise ValueError("svg_source_export_template_font_binding_mismatch")
    return frame


def verify_source_template_fonts(receipt, furniture, font_manifest):
    from models.svg_template_frame import SvgTemplateFontManifest
    from services.svg_templates.frame_fonts import resolve_font_manifest
    from services.svg_templates.glyph_fallback import checked_superset

    frame = verify_source_template_furniture(receipt, furniture)
    effective = SvgTemplateFontManifest.model_validate(
        receipt["template_composition"].get("body_font_manifest") or frame.font_manifest)
    target = SvgTemplateFontManifest.model_validate(font_manifest)
    checked_superset(frame.font_manifest, effective)
    resolve_font_manifest(target)
    if (target != effective
            or furniture["generated_template_frame"].get("font_manifest_digest") != target.digest):
        raise ValueError("svg_source_export_template_font_binding_mismatch")

