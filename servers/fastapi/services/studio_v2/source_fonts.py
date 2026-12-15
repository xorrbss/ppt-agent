"""Freeze V1 supplemental glyph evidence for one owner-scoped Studio selection."""
from __future__ import annotations

import asyncio
import json
from pathlib import PurePosixPath

from services.source_content.pptx_package_parts import R_NS, _resolve_target
from services.svg_templates.glyph_fallback import KEY, bind_glyphs, effective_glyph_manifest
from services.svg_templates.selection_material import template_package
from .assets import _JSON, _load, _save


def font_parts(package, presentation, numbers):
    """Use presentation order, not slide filenames. Read only validated internal parts."""
    def targets(name, kind):
        part = PurePosixPath(name)
        rels = str(part.parent / "_rels" / (part.name + ".rels"))
        if rels not in package.member_names:
            return {}
        return {rel.attrib["Id"]: _resolve_target(name, rel.attrib["Target"])
                for rel in package.read_xml(rels)
                if rel.get("Type", "").endswith("/" + kind) and rel.get("TargetMode") != "External"}

    slides = targets("ppt/presentation.xml", "slide")
    order = presentation.findall("./{*}sldIdLst/{*}sldId")
    selected = set()
    for number in numbers:
        name = slides.get(order[number - 1].get(f"{{{R_NS}}}id"))
        if not name or name not in package.member_names:
            raise ValueError("studio_source_file")
        selected.add(name)
        selected.update(targets(name, "chart").values())
    return selected


def admission_binding(frames, pin, characters):
    primary = frames.adaptations[0].frame.font_manifest
    return bind_glyphs(primary, pin, characters)


async def store_binding(session, scope, operation_id, binding):
    # Never put font bytes into a prompt, Page.plan, status or document settings.
    payload = json.dumps(binding, ensure_ascii=False, separators=(",", ":")).encode()
    return await _save(session, scope, operation_id, payload, _JSON)


async def resolve_body_fonts(session, scope, settings, primary, *, snapshot=None):
    ref = settings.get("body_fonts_ref")
    expected = (settings.get("theme") or {}).get("body_fonts_digest")
    if ref is None and expected is None:
        return None
    if not ref or not expected:
        raise ValueError("studio_body_font_unbound")
    binding = json.loads(await _load(session, scope, ref, {_JSON}))
    if not isinstance(binding, dict) or binding.get("digest") != expected:
        raise ValueError("studio_body_font_unbound")
    # Replay consumes only the frozen, byte-verified V1 manifest.
    effective = await asyncio.to_thread(
        effective_glyph_manifest, primary, settings["template_pin"], binding)
    if snapshot is not None:
        snapshot[KEY] = binding
    return effective


async def attach_export_fonts(session, scope, settings, snapshot):
    selection = snapshot["svg_template"]
    if selection["template_pin"] != settings["template_pin"]:
        raise ValueError("studio_body_font_unbound")
    return await resolve_body_fonts(
        session, scope, settings, template_package(selection)["font_manifest"], snapshot=snapshot)
