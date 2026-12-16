"""Registered style carrier and joint source/template identity for durable restyles."""
from __future__ import annotations

from copy import deepcopy

from utils.authored_styles import AuthoredStyle
from utils.hashing import canonical_json_digest


def registered_source_style(request) -> AuthoredStyle:
    selection = getattr(request, "_svg_template_selection", None)
    if not isinstance(selection, dict) or selection.get("mode") != "template-redesign":
        raise ValueError("svg_template_admission_required")
    pin = request.svg_template_pin
    pin = pin.model_dump(mode="json", by_alias=True) if hasattr(pin, "model_dump") else pin
    if selection.get("template_pin") != pin:
        raise ValueError("svg_template_execution_snapshot_conflict")
    profile = selection["style_projection"]
    tokens = profile.get("tokens") or {}
    fonts = profile.get("fonts") or {}
    background = tokens.get("background", "#FFFFFF")
    accent = tokens.get("accent", "#2563EB")
    return AuthoredStyle(
        id="svg-template:" + pin["templateId"], name="Registered source template",
        description="Immutable registered template with verbatim source content",
        preview_bg=background, preview_accent=accent, brief="",
        background_color=background, primary_color=accent,
        heading_font=(fonts.get("heading") or {}).get("family"),
        body_font=(fonts.get("body") or {}).get("family"),
    )


def source_template_binding(request) -> dict:
    """Couple independently admitted identities without copying source payloads."""
    selection = getattr(request, "_svg_template_selection", None)
    source = getattr(request, "_svg_source_binding", None)
    if not isinstance(selection, dict) or not isinstance(source, dict):
        raise ValueError("svg_source_input_binding_required")
    page_ids = source.get("pageIds")
    if (not isinstance(page_ids, list) or not page_ids
            or len(set(page_ids)) != len(page_ids)
            or len(page_ids) != getattr(request, "n_slides", None)):
        raise ValueError("svg_source_input_binding_mismatch")
    outline = getattr(request, "_source_document_outline", None)
    if outline is not None and (
            [slide.source_unit_id for slide in outline.slides] != page_ids
            or len({slide.source_index for slide in outline.slides}) != len(page_ids)):
        raise ValueError("svg_source_input_binding_mismatch")
    return {"version": "svg-source-registered-template/v1",
            "templatePin": deepcopy(selection["template_pin"]),
            "selectionDigest": selection["digest"],
            "sourceInputDigest": canonical_json_digest(source),
            "manifestDigest": source["manifestDigest"],
            "sourceDigest": source["sourceDigest"], "pageIds": list(page_ids),
            "canvasDigest": source["canvasDigest"]}


def validate_source_template_export(snapshot, marker, receipts, canvas) -> None:
    from services.svg_templates.generation import template_selection
    from services.document_canvas import canvas_digest

    selection = template_selection(snapshot)
    binding = snapshot.get("source_template_binding")
    if selection is None and binding is None:
        return
    if (not isinstance(binding, dict) or selection is None
            or binding.get("version") != "svg-source-registered-template/v1"
            or binding.get("templatePin") != selection["template_pin"]
            or binding.get("selectionDigest") != selection["digest"]
            or binding.get("manifestDigest") != marker["manifestDigest"]
            or binding.get("canvasDigest") != canvas_digest(canvas)
            or not isinstance(binding.get("pageIds"), list)
            or len(binding["pageIds"]) != marker["pageCount"]
            or len(set(binding["pageIds"])) != marker["pageCount"]):
        raise ValueError("svg_source_template_binding_mismatch")
    from services.svg_templates.supplied_authoring import read_policy
    governing_policy = read_policy(snapshot)
    from services.svg_templates.source_brand import check_footer_pin
    for index, receipt in enumerate(receipts):
        if receipt is not None:
            check_footer_pin(snapshot, index, receipt)
        governing = (receipt or {}).get("source_governing_copy")
        if governing is not None and (governing_policy is None
                or governing_policy["governing"] != "grounded-body"
                or governing.get("policy_digest") != governing_policy["digest"]
                or governing.get("template_profile_digest") != governing_policy["template_profile_digest"]):
            raise ValueError("svg_source_governing_policy_mismatch")
        if receipt is not None and (
                receipt.get("source_page_id") != binding["pageIds"][index]
                or receipt.get("source_digest") != binding.get("sourceDigest")):
            raise ValueError("svg_source_template_binding_mismatch")


def bind_registered_source_fonts(snapshot: dict) -> None:
    """Freeze source and body typography against the same registered font bytes."""
    from services.svg_templates.selection_material import template_package
    from utils.svg_template_rules import _digest

    selection = snapshot["svg_template"]
    assets = template_package(selection)["font_manifest"]["assets"]
    source = snapshot["source_template"]
    for role in ("heading", "body", "table"):
        family = snapshot["tokens"]["heading_font" if role == "heading" else "body_font"]
        choices = [asset for asset in assets if asset["family"] == family]
        if not choices:
            raise ValueError("svg_template_fonts_missing")
        preferred = 700 if role == "heading" else 400
        asset = min(choices, key=lambda item: (abs(item["weight"] - preferred), item["weight"], item["digest"]))
        source["fonts"][role].update(family=family, weight=asset["weight"], digest=asset["digest"])
    if isinstance(source.get("identity"), dict):
        source["identity"]["typography"] = deepcopy(source["fonts"])
        source["identity"]["font_policy"] = "Use the pinned registered template font assets."
    source["digest"] = _digest({key: value for key, value in source.items() if key != "digest"})


def registered_source_font_profile(snapshot: dict) -> str:
    """Validate frozen role faces and return the existing renderer manifest identity.

    The owner-admitted selection material must already be loaded. This marker
    binds checkpoints and source receipts; template rendering still receives
    the verified manifest, never the built-in source-only font profile.
    """
    from services.svg_renderer import TEMPLATE_FONT_PROFILE
    from services.svg_templates.frame_fonts import resolve_font_manifest
    from services.svg_templates.generation import template_selection
    from services.svg_templates.selection_material import template_package

    selection = template_selection(snapshot)
    binding = snapshot.get("source_template_binding")
    if (selection is None or selection.get("mode") != "template-redesign"
            or not isinstance(binding, dict)
            or binding.get("version") != "svg-source-registered-template/v1"
            or binding.get("templatePin") != selection.get("template_pin")
            or binding.get("selectionDigest") != selection.get("digest")):
        raise ValueError("svg_source_template_binding_mismatch")
    manifest = template_package(selection)["font_manifest"]
    resolve_font_manifest(manifest)
    source = snapshot.get("source_template") or {}
    roles = source.get("fonts")
    if not isinstance(roles, dict) or set(roles) != {"heading", "body", "table"}:
        raise ValueError("svg_template_font_snapshot_invalid")
    # Reuse the admission producer's deterministic role selection, on a copy:
    # a different valid face is still not the face frozen for this role.
    expected = {**snapshot, "source_template": deepcopy(source)}
    if any(not isinstance(role, dict) for role in roles.values()):
        raise ValueError("svg_template_font_snapshot_invalid")
    bind_registered_source_fonts(expected)
    if expected["source_template"]["fonts"] != roles:
        raise ValueError("svg_template_font_snapshot_invalid")
    from services.svg_templates.glyph_fallback import effective_template_font_manifest
    return TEMPLATE_FONT_PROFILE + "|" + effective_template_font_manifest(snapshot)["digest"]
