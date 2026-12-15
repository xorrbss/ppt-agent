"""Bind already admitted registered furniture to a Studio body, without source-restyle claims."""
from __future__ import annotations

from dataclasses import dataclass, field
from string import Formatter

from models.document_canvas import DocumentCanvasMetadata
from models.svg_template_frame import (
    OPTIONAL_HEADER_KEYS, FrameRect, SvgTemplateFontManifest, SvgTemplateFrame,
    SvgTemplateFrameAdaptation, SvgTemplatePackage,
)
from services.svg_templates.font_admission import validate_template_export_fonts
from services.svg_templates.frame_composition import (
    adapt_frame, compose_frame_svg, render_frame_groups,
)
from services.svg_templates.frame_fonts import (
    artifact_digest, font_validation_scope, matched_font_asset, resolve_font_manifest,
)
from services.svg_templates.generation import automatic_frame_id, template_page_role
from services.svg_templates.header_fields import field_dependencies

from .art_direction import page_role
from .body_guidance import BodyGuide
from .composite_layout import infer_heading
from .composition import Composition
from .registered_fields import field_text, fields, split_number
from .registered_roles import NATIVE_ROLES, role_page, shared_section_id
from .source_theme import PACKAGED_LAYOUTS, SHARED_SECTION_LAYOUTS


@dataclass(frozen=True)
class FrameSet:
    """Request-local material. Never persist hydrated frame/font bytes in document settings."""

    adaptations: tuple[SvgTemplateFrameAdaptation, ...]
    shared_body_frame_id: str | None
    preferred_font: str | None
    body_size: float
    numbers: tuple[int, ...] = ()
    theme_digest: str | None = None
    body_layout: str = "adaptive-v1"

    # Populated by DesignPackage only. Never let a feature frame participate
    # in the legacy automatic body ranking, even on the first selected page.
    roles: tuple[SvgTemplateFrameAdaptation, ...] = ()
    body_font_manifest: SvgTemplateFontManifest | None = field(default=None, repr=False)
    whole_labels: bool = False
    guides: tuple[BodyGuide, ...] = ()
    emphasis_policy: str | None = None
    align_inset_rules: bool = False

    def __post_init__(self):
        # Verify frozen bytes once here. The compositor checks the superset
        # against the selected frame without changing its own font manifest.
        if self.body_font_manifest is not None:
            if not isinstance(self.body_font_manifest, SvgTemplateFontManifest):
                raise ValueError("studio_frame_body_font_manifest_invalid")
            resolve_font_manifest(self.body_font_manifest)

    def includes(self, adaptation: SvgTemplateFrameAdaptation) -> bool:
        if adaptation.frame.role == "body":
            return any(adaptation is a for a in self.adaptations)
        return (self.body_layout in PACKAGED_LAYOUTS and adaptation.frame.role in NATIVE_ROLES
                and any(adaptation is a for a in self.roles))


@dataclass(frozen=True)
class FrameBinding:
    adaptation: SvgTemplateFrameAdaptation
    body_region: FrameRect
    body_font: str
    bound_fields: frozenset[str]
    _values: tuple[tuple[str, str], ...]
    origin: FrameSet
    page_index: int
    source_title: str | None = None
    source_role: str | None = None

    @property
    def frame(self) -> SvgTemplateFrame:
        return self.adaptation.frame

    def body_page(self, page: Composition) -> Composition:
        """Use the same source occurrences in the frame fitter and the body."""
        if self.origin.numbers and self.origin.numbers[self.page_index] != page.number:
            raise ValueError("studio_frame_selection_changed")
        return role_page(page, self.source_role or self.frame.role)

    @property
    def dynamic_values(self) -> dict[str, str]:
        # A caller cannot change what was checked after the body omitted those fields.
        return dict(self._values)


def validated_package(material: dict) -> SvgTemplatePackage:
    """Verify the material already admitted by the catalog for this principal."""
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
    return package


def verified_adaptation(package: SvgTemplatePackage, frame: SvgTemplateFrame) -> SvgTemplateFrameAdaptation:
    keys = {e.dynamic_key for e in frame.elements if e.dynamic_key}
    if (frame.source_digest != package.source_digest
            or frame.source_canvas != package.source_canvas
            or not frame.elements or keys != set(frame.dynamic_fields)
            or len({e.element_id for e in frame.elements}) != len(frame.elements)):
        raise ValueError("studio_frame_identity_mismatch")
    return adapt_frame(frame, package.source_canvas)


def preferred_body_font(material: dict) -> str | None:
    profile = material.get("style_projection")
    if not isinstance(profile, dict):
        raise ValueError("studio_frame_profile_invalid")
    fonts = profile.get("fonts") or {}
    body = (fonts.get("body") or {}) if isinstance(fonts, dict) else None
    if not isinstance(body, dict):
        raise ValueError("studio_frame_profile_invalid")
    return body.get("family")


@font_validation_scope()
def prepare_frame_set(material: dict) -> FrameSet:
    """Keep the original body-only candidate set and ordering for saved jobs."""
    package = validated_package(material)
    adaptations = tuple(verified_adaptation(package, frame) for frame in package.frames
                        if frame.role == "body")
    if not adaptations:
        raise ValueError("studio_body_frame_missing")
    return body_frame_set(package, adaptations, preferred_body_font(material))


def body_frame_set(package: SvgTemplatePackage, adaptations: tuple[SvgTemplateFrameAdaptation, ...],
                   preferred: str | None) -> FrameSet:
    """Project the same body candidates from either verified preparation path."""
    bodies = tuple(item for item in adaptations if item.frame.role == "body")
    if not bodies:
        raise ValueError("studio_body_frame_missing")
    style = package.body_composition
    size = style.grammar.text_sizes[1] if style else None
    return FrameSet(bodies, package.shared_body_frame_id, preferred, size or 18.0)


def native_role(role: str) -> str:
    """Resolve explicit Studio semantics without inferring roles from output position."""
    if not isinstance(role, str) or not role:
        raise ValueError("studio_frame_role_required")
    return template_page_role("body" if role in {"mixed", "flow"} else role, 0, 1)


def _lookup_role(
    adaptations: tuple[SvgTemplateFrameAdaptation, ...], role: str, *,
    frame_id: str | None = None, shared_body_frame_id: str | None = None,
) -> SvgTemplateFrameAdaptation:
    """Exact lookup only. A missing section must never resolve to a body frame."""
    target = native_role(role)
    if frame_id is None and target == "body":
        frame_id = shared_body_frame_id
    matches = [a for a in adaptations if a.frame.role == target
               and (frame_id is None or a.frame.frame_id == frame_id)]
    if not matches:
        raise ValueError("studio_frame_role_unavailable")
    if len(matches) != 1:
        raise ValueError("studio_frame_role_ambiguous")
    return matches[0]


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


def _source_values(page: Composition, planned, footer: bool):
    """Each source group is consumed as a whole, even across reviewed runs."""
    groups = fields(page)
    dependencies = {name for _, required in planned for name in required}
    sources = {}
    owners = {}

    def assign(key, owner, text):
        if text:
            sources[key] = " ".join(text.splitlines())
            owners[key] = owner

    def numbered(key, number_key, owner, text):
        if key in dependencies and number_key in dependencies and number_key not in owners:
            number, text = split_number(text)
            assign(number_key, owner, number)
        assign(key, owner, text)

    title = groups.get("title", ())
    context = groups.get("subtitle", ())
    # A reviewed title may explicitly name the ordinal in the same pattern.
    ordinal = "section_number"
    for element, required in planned:
        if element.dynamic_key == "title" and "title" in required:
            numbers = required & {"section_number", "chapter_number", "breadcrumb_number"}
            if len(numbers) > 1:
                raise ValueError("studio_frame_title_ambiguous")
            if numbers:
                ordinal = next(iter(numbers))
    numbered("title", ordinal, "title", field_text(title, " "))

    # A reviewed path may consume both the chapter label above the title and
    # the more specific route below it. Never subtract a repeated title string.
    if "chapter_title" in dependencies and "breadcrumb" in dependencies:
        chapter = tuple(s for s in context if s["y"] + s["h"] <= title[0]["y"])
        path = tuple(s for s in context if s["y"] >= title[0]["y"] + title[0]["h"])
        if len(chapter) + len(path) != len(context):
            raise ValueError("studio_frame_context_ambiguous")
        numbered("chapter_title", "chapter_number", "subtitle", field_text(chapter))
        numbered("breadcrumb", "breadcrumb_number", "subtitle", field_text(path))
    elif "breadcrumb" in dependencies:
        numbered("breadcrumb", "breadcrumb_number", "subtitle", field_text(context))
    elif "chapter_title" in dependencies:
        numbered("chapter_title", "chapter_number", "subtitle", field_text(context))

    note = "takeaway" if footer else "lead"
    assign("governing", note, field_text(groups.get(note, ())))
    assign("page_number", "page_number", str(page.number))
    values = {name: sources.get(name, "") for name in dependencies}
    for element, _ in planned:
        values.setdefault(element.dynamic_key, "")
    return values, owners


def dynamic_plan(frame: SvgTemplateFrame):
    """The exact dependencies used for both capability inspection and rendering."""
    planned = []
    for element in frame.elements:
        key, field = element.dynamic_key, element.header_field
        if not key:
            if field and field.key != "fixed":
                raise ValueError("studio_frame_field_invalid")
            continue
        if element.kind != "text" or element.layer != "foreground" or (field and field.key != key):
            raise ValueError("studio_frame_field_invalid")
        planned.append((element, field_dependencies(field) if field else {key}))
    return planned


def optional_field(element) -> bool:
    if element.header_field:
        return element.header_field.hide_when_missing
    return element.dynamic_key in OPTIONAL_HEADER_KEYS and element.dynamic_key not in {
        "chapter_number", "chapter_title",
    }


def _fit_fields(frame: SvgTemplateFrame, page: Composition, brand: str):
    """Never remove a source field merely because a slot was requested."""
    slots = [e for e in frame.elements if e.dynamic_key == "governing"]
    if len(slots) > 1:
        raise ValueError("studio_frame_governing_ambiguous")
    footer = bool(slots and slots[0].bounds.y >= frame.body_region.y + frame.body_region.height)
    planned = dynamic_plan(frame)
    values, owners = _source_values(page, planned, footer)
    active = []
    for element, required in planned:
        if not all(values[name] for name in required):
            if not optional_field(element):
                raise ValueError("studio_frame_required_value_missing")
            continue
        active.append(element)

    # Use the registered fitter. Legacy slots can truncate, so success alone
    # does not establish that every source occurrence is present exactly once.
    groups = render_frame_groups(frame, dynamic_values=values)
    visible = {node.get("id"): "".join(node.itertext()) for group in groups for node in group}
    if brand and not any(
        not e.dynamic_key and e.kind == "text" and visible.get(e.element_id, "").strip() == brand
        for e in frame.elements
    ):
        raise ValueError("studio_frame_brand_conflict")
    bound = set()
    seen = set()
    for element in active:
        field = element.header_field
        patterns = field.run_templates if field else None
        if field and field.text_template is not None:
            patterns = (field.text_template,)
        patterns = patterns or ("{" + element.dynamic_key + "}",)
        args = {**values, "page_number": page.number}
        expected = "".join(pattern.format_map(args) for pattern in patterns)
        drawn = visible.get(element.element_id)
        if not drawn or drawn != expected:
            raise ValueError("studio_frame_source_text_mismatch")
        # Count placeholders, not substrings. Distinct shapes may have the
        # same text, and a path can legitimately contain the main title.
        for pattern in patterns:
            for _, key, _, _ in Formatter().parse(pattern):
                if key is None:
                    continue
                if key in seen:
                    raise ValueError("studio_frame_source_text_mismatch")
                seen.add(key)
                bound.add(owners[key])
    if any(owner in bound and key not in seen for key, owner in owners.items()):
        raise ValueError("studio_frame_partial_binding")
    return values, frozenset(bound)


def _select_body(options: FrameSet, page: Composition) -> SvgTemplateFrameAdaptation:
    # Only selector inputs cross this boundary, never image/font bytes.
    candidates = [a.frame.model_dump(mode="json", include={
        "frame_id": True, "role": True, "dynamic_fields": True,
        "body_region": True, "forbidden_regions": True,
        "elements": {"__all__": {"dynamic_key", "header_field"}},
    }) for a in options.adaptations]
    selected = automatic_frame_id(
        candidates, page.number - 1, role="body", shared_body_frame_id=options.shared_body_frame_id,
        content="\n".join(item["text"] for item in page.elements if item["kind"] == "text"),
        body_size=options.body_size,
    )
    return next(a for a in options.adaptations if a.frame.frame_id == selected)


@font_validation_scope()
def bind_frame(options: FrameSet, canvas: DocumentCanvasMetadata, raw: dict, page: Composition,
               *, brand: str, index: int, total: int) -> FrameBinding:
    """Validate output order separately. Sampling retains the original source folio."""
    if type(index) is not int or type(total) is not int or not 0 <= index < total:
        raise ValueError("studio_frame_position_invalid")
    if options.numbers and (len(options.numbers) != total or options.numbers[index] != page.number):
        raise ValueError("studio_frame_selection_changed")
    canvas = DocumentCanvasMetadata.model_validate(canvas)
    if type(page.number) is not int or page.number < 1:
        raise ValueError("studio_frame_position_invalid")
    if (page.number != raw["number"] or (raw["width"], raw["height"]) != (page.width, page.height)
            or (page.width, page.height) != (canvas.width_px, canvas.height_px)
            or canvas != options.adaptations[0].target_canvas):
        raise ValueError("studio_frame_canvas_mismatch")
    role = raw.get("role") or page_role(raw, page)
    source_title = None
    if role in {"body", "data", "mixed", "flow"}:
        page = infer_heading(page)
        adaptation = _select_body(options, page)
    elif role == "section" and options.body_layout in SHARED_SECTION_LAYOUTS:
        candidates = ({"frame_id": a.frame.frame_id, "role": a.frame.role}
                      for a in (*options.adaptations, *options.roles))
        shared = shared_section_id(candidates, options.shared_body_frame_id)
        adaptation = _lookup_role(options.adaptations, "body", frame_id=shared)
        page = infer_heading(role_page(page, role))
        source_title = field_text(fields(page).get("title", ()), " ") or None
    else:
        if options.body_layout not in PACKAGED_LAYOUTS:
            raise ValueError("studio_frame_role_unsupported")
        adaptation = _lookup_role(options.roles, role)
        if role != adaptation.frame.role:
            raise ValueError("studio_frame_role_mismatch")
        if not options.includes(adaptation):
            raise ValueError("studio_frame_role_unsupported")
        page = infer_heading(role_page(page, adaptation.frame.role))
        source_title = field_text(fields(page).get("title", ()), " ") or None
    if adaptation.target_canvas != canvas or adaptation.frame.source_canvas != canvas:
        raise ValueError("studio_frame_canvas_mismatch")
    frame = adaptation.frame
    family = _body_font(frame, options.preferred_font)
    values, bound = _fit_fields(frame, page, brand)
    return FrameBinding(adaptation, _body_region(frame), family, bound,
                        tuple(sorted(values.items())), options, index, source_title,
                        role if role == "section" else None)


def compose_registered_svg(binding: FrameBinding, body_svg: str) -> str:
    """Compose once. The caller must measure body paint and rebind native declarations."""
    manifest = binding.origin.body_font_manifest
    return compose_frame_svg(binding.adaptation, body_svg, dynamic_values=binding.dynamic_values,
                             **({"body_font_manifest": manifest} if manifest is not None else {}))
