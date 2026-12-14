"""Bind already admitted registered furniture to a Studio body, without source-restyle claims."""
from __future__ import annotations

from dataclasses import dataclass
import re

from models.document_canvas import DocumentCanvasMetadata
from models.svg_template_frame import (
    OPTIONAL_HEADER_KEYS, FrameRect, SvgTemplateFrame, SvgTemplateFrameAdaptation, SvgTemplatePackage,
)
from services.svg_templates.font_admission import validate_template_export_fonts
from services.svg_templates.frame_composition import (
    adapt_frame, compose_frame_svg, render_frame_groups,
)
from services.svg_templates.frame_fonts import (
    artifact_digest, font_validation_scope, matched_font_asset,
)
from services.svg_templates.generation import automatic_frame_id
from services.svg_templates.header_fields import field_dependencies

from .art_direction import page_role
from .composite_layout import infer_heading
from .composition import Composition


@dataclass(frozen=True)
class FrameSet:
    """Request-local material. Never persist hydrated frame/font bytes in document settings."""

    adaptations: tuple[SvgTemplateFrameAdaptation, ...]
    shared_body_frame_id: str | None
    preferred_font: str | None
    body_size: float


@dataclass(frozen=True)
class FrameBinding:
    adaptation: SvgTemplateFrameAdaptation
    body_region: FrameRect
    body_font: str
    bound_fields: frozenset[str]
    _values: tuple[tuple[str, str], ...]

    @property
    def frame(self) -> SvgTemplateFrame:
        return self.adaptation.frame

    @property
    def dynamic_values(self) -> dict[str, str]:
        # A caller cannot change what was checked after the body omitted those fields.
        return dict(self._values)


@font_validation_scope()
def prepare_frame_set(material: dict) -> FrameSet:
    """Only call on the result of load_material for an admitted, framed version."""
    if not isinstance(material, dict) or material.get("schema_version") != "svg-template-material/v1":
        raise ValueError("studio_frame_material_invalid")
    package = SvgTemplatePackage.model_validate(material.get("package"))
    if package.digest != artifact_digest(package):
        raise ValueError("svg_template_package_digest_mismatch")
    if package.registration_state == "failed" or any(i.severity == "blocked" for i in package.issues):
        raise ValueError("studio_frame_package_blocked")
    # Fixed-glyph preview needs its own screen placement and PNG binding.
    if package.schema_version.endswith("/v3"):
        raise ValueError("studio_frame_glyph_preview_unsupported")
    ids = {frame.frame_id for frame in package.frames}
    if len(ids) != len(package.frames) or not all(ids):
        raise ValueError("studio_frame_id_invalid")
    validate_template_export_fonts(package.font_manifest)
    adaptations = []
    for frame in package.frames:
        if frame.role != "body":
            continue
        keys = {e.dynamic_key for e in frame.elements if e.dynamic_key}
        if (frame.source_digest != package.source_digest
                or frame.source_canvas != package.source_canvas
                or not frame.elements or keys != set(frame.dynamic_fields)
                or len({e.element_id for e in frame.elements}) != len(frame.elements)):
            raise ValueError("studio_frame_identity_mismatch")
        adaptations.append(adapt_frame(frame, package.source_canvas))
    if not adaptations:
        raise ValueError("studio_body_frame_missing")
    profile = material.get("style_projection")
    if not isinstance(profile, dict):
        raise ValueError("studio_frame_profile_invalid")
    fonts = profile.get("fonts") or {}
    body = (fonts.get("body") or {}) if isinstance(fonts, dict) else None
    if not isinstance(body, dict):
        raise ValueError("studio_frame_profile_invalid")
    preferred = body.get("family")
    style = package.body_composition
    size = style.grammar.text_sizes[1] if style else None
    return FrameSet(tuple(adaptations), package.shared_body_frame_id, preferred, size or 18.0)


def _body_font(frame: SvgTemplateFrame, preferred: str | None) -> str:
    # Use only families in the selected frame. The compositor resolves each
    # weight against this same verified manifest, without host font lookup.
    manifest = frame.font_manifest
    families = list(dict.fromkeys(asset.family for asset in manifest.assets))
    if preferred in families:
        families.remove(preferred)
        families.insert(0, preferred)
    for family in families:
        if all(matched_font_asset(manifest, family, weight) for weight in ("400", "700")):
            return family
    raise ValueError("studio_frame_body_font_missing")


def _body_region(frame: SvgTemplateFrame) -> FrameRect:
    """A Studio layout has a single rectangle. Reserve interior furniture before layout."""
    region = frame.body_region
    canvas = frame.source_canvas
    if (region.x < 0 or region.y < 0 or region.x + region.width > canvas.width_px
            or region.y + region.height > canvas.height_px):
        raise ValueError("svg_template_body_region_invalid")
    for reserved in frame.forbidden_regions:
        x, y = region.x, region.y
        right, bottom = x + region.width, y + region.height
        x1, y1 = reserved.x + reserved.width, reserved.y + reserved.height
        if x1 <= x or y1 <= y or reserved.x >= right or reserved.y >= bottom:
            continue
        # Keep the largest complete strip. Later cuts only reduce the usable area.
        strips = ((x, y, region.width, reserved.y - y), (x, y1, region.width, bottom - y1),
                  (x, y, reserved.x - x, region.height), (x1, y, right - x1, region.height))
        x, y, w, h = max(strips, key=lambda box: box[2] * box[3])
        if w <= 0 or h <= 0:
            raise ValueError("studio_frame_body_unavailable")
        region = FrameRect(x=x, y=y, width=w, height=h)
    if region.width <= 0 or region.height <= 0:
        raise ValueError("studio_frame_body_unavailable")
    return region


def _fit_fields(frame: SvgTemplateFrame, page: Composition, index: int, brand: str):
    """Never remove a source field merely because a slot was requested."""
    from .registered_body import source_fields

    fields = source_fields(page)
    if page.heading:
        rank = [(s["w"], s["y"]) for s in page.heading]
        if rank.count(max(rank)) != 1:
            raise ValueError("studio_frame_title_ambiguous")
    # A reviewed governing slot below the body represents the concluding note.
    # The compositor takes one value per key, so two distinct slots cannot share it.
    slots = [e for e in frame.elements if e.dynamic_key == "governing"]
    if len(slots) > 1:
        raise ValueError("studio_frame_governing_ambiguous")
    footer = slots and slots[0].bounds.y >= frame.body_region.y + frame.body_region.height
    source_keys = {"title": "title", "breadcrumb": "subtitle",
                   "governing": "takeaway" if footer else "lead"}
    source = {key: " ".join(fields.get(name, "").splitlines()) for key, name in source_keys.items()}
    section = re.match(r"^\s*(\d+(?:\.\d+)*)[.)\s]", source["title"])
    source.update(page_number=str(index + 1), section_number=section.group(1) if section else "")

    active = []
    values = {}
    for element in frame.elements:
        key, field = element.dynamic_key, element.header_field
        if not key:
            if field and field.key != "fixed":
                raise ValueError("studio_frame_field_invalid")
            continue
        if element.kind != "text" or element.layer != "foreground" or (field and field.key != key):
            raise ValueError("studio_frame_field_invalid")
        required = field_dependencies(field) if field else {key}
        for name in required | {key}:
            values[name] = source.get(name, "")
        if not all(values[name] for name in required):
            # Legacy path/requirement slots can be omitted by the compositor.
            # Chapter tabs still require explicit authorization to hide.
            optional = (field.hide_when_missing if field else
                        key in OPTIONAL_HEADER_KEYS and key not in {"chapter_number", "chapter_title"})
            if not optional:
                raise ValueError("studio_frame_required_value_missing")
            continue
        active.append((element, required))

    # This is the same registered text fitter used by compose_frame_svg. Some legacy
    # slots can truncate, so a successful fit alone is not a source-text witness.
    groups = render_frame_groups(frame, dynamic_values=values)
    visible = {node.get("id"): "".join(node.itertext()) for group in groups for node in group}
    if brand and not any(
        not e.dynamic_key and e.kind == "text" and visible.get(e.element_id, "").strip() == brand
        for e in frame.elements
    ):
        raise ValueError("studio_frame_brand_conflict")
    bound = set()
    for element, required in active:
        field = element.header_field
        patterns = field.run_templates if field else None
        if field and field.text_template is not None:
            patterns = (field.text_template,)
        if patterns:
            # The field schema permits integer formatting only for page_number.
            args = {**values, "page_number": index + 1}
            expected = "".join(pattern.format_map(args) for pattern in patterns)
        else:
            expected = values[element.dynamic_key]
        drawn = visible.get(element.element_id)
        if not drawn or drawn != expected:
            raise ValueError("studio_frame_source_text_mismatch")
        for key in required:
            if key == "page_number":
                # Do not suppress a different literal source folio on reordered pages.
                if page.number == index + 1 and drawn == str(page.number):
                    bound.add("page_number")
            elif key in source_keys:
                name = source_keys[key]
                if name in bound or drawn.count(values[key]) != 1:
                    raise ValueError("studio_frame_source_text_mismatch")
                bound.add(name)
    return values, frozenset(bound)


@font_validation_scope()
def bind_frame(options: FrameSet, canvas: DocumentCanvasMetadata, raw: dict, page: Composition,
               *, brand: str, index: int, total: int) -> FrameBinding:
    """index is zero-based output order. The original slide number only identifies input."""
    if type(index) is not int or type(total) is not int or not 0 <= index < total:
        raise ValueError("studio_frame_position_invalid")
    canvas = DocumentCanvasMetadata.model_validate(canvas)
    if (page.number != raw["number"] or (raw["width"], raw["height"]) != (page.width, page.height)
            or (page.width, page.height) != (canvas.width_px, canvas.height_px)
            or (raw["width_emu"], raw["height_emu"]) != (
                canvas.physical_size.width_emu, canvas.physical_size.height_emu)
            or canvas != options.adaptations[0].target_canvas):
        raise ValueError("studio_frame_canvas_mismatch")
    if (raw.get("role") or page_role(raw, page)) not in {"body", "data", "mixed", "flow"}:
        raise ValueError("studio_frame_role_unsupported")
    page = infer_heading(page)
    # Only selector inputs cross this boundary, never image/font bytes.
    candidates = [a.frame.model_dump(mode="json", include={
        "frame_id": True, "role": True, "dynamic_fields": True,
        "body_region": True, "forbidden_regions": True,
        "elements": {"__all__": {"dynamic_key", "header_field"}},
    }) for a in options.adaptations]
    selected = automatic_frame_id(
        candidates, index, role="body", shared_body_frame_id=options.shared_body_frame_id,
        content="\n".join(item["text"] for item in page.elements if item["kind"] == "text"),
        body_size=options.body_size,
    )
    adaptation = next(a for a in options.adaptations if a.frame.frame_id == selected)
    frame = adaptation.frame
    family = _body_font(frame, options.preferred_font)
    values, bound = _fit_fields(frame, page, index, brand)
    return FrameBinding(adaptation, _body_region(frame), family, bound, tuple(sorted(values.items())))


def compose_registered_svg(binding: FrameBinding, body_svg: str) -> str:
    """Compose once. The caller must measure body paint and rebind native declarations."""
    return compose_frame_svg(binding.adaptation, body_svg, dynamic_values=binding.dynamic_values)
