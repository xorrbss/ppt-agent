"""Project a published component style onto the source deck's own canvas."""
from __future__ import annotations

import asyncio
from dataclasses import fields, replace
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

from models.svg_template_pin import TemplatePin
from utils.hashing import canonical_json_sha256


from .composite_objects import Palette


Rgb = Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}$")]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class SourceTheme(BaseModel):
    """The render projection, also the unversioned format of older documents."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    palette: Palette
    light_header: StrictBool
    title_size: int = Field(strict=True, ge=28, le=38)
    table: dict[str, Rgb] | None = None

    @field_validator("palette", mode="before")
    @classmethod
    def complete_palette(cls, value):
        # Palette defaults are for unpinned decks, never for a partial snapshot.
        if not isinstance(value, Palette) and (
            not isinstance(value, dict) or set(value) != {f.name for f in fields(Palette)}
        ):
            raise ValueError("studio_palette_incomplete")
        return value

    @field_validator("table")
    @classmethod
    def complete_table(cls, value):
        if value is not None and set(value) != {"header", "body", "band", "stub"}:
            raise ValueError("studio_table_style_incomplete")
        return value

    def apply(self, plan: dict) -> dict:
        return {**plan, "light_header": self.light_header, "title_size": self.title_size,
                "table_style": self.table}


_SCHEMA = "studio-source-design/v1"


class RegisteredTheme(SourceTheme):
    """Pin the projected style and its verified source material without copying assets."""

    schema_version: Literal["studio-source-design/v1"]
    material_sha256: Digest
    binding_sha256: Digest

    @classmethod
    def bind(cls, pin: dict, material_sha256: str, projection: SourceTheme) -> RegisteredTheme:
        data = {**projection.model_dump(mode="json"), "schema_version": _SCHEMA,
                "material_sha256": material_sha256}
        return cls(**data, binding_sha256=canonical_json_sha256([pin, data]))


class FramedTheme(RegisteredTheme):
    """The immutable registered revision and page selection used by this job."""

    schema_version: Literal["studio-source-design/v2"]
    frame_policy: Literal["registered"]
    selection_sha256: Digest


BodyLayout = Literal["source-v1", "adaptive-v1", "adaptive-v2", "adaptive-v3", "adaptive-v4", "adaptive-v5", "adaptive-v6", "adaptive-v7", "guided-v1"]
GUIDED_LAYOUT = "guided-v1"
EDITORIAL_LAYOUTS = ("adaptive-v6", "adaptive-v7", GUIDED_LAYOUT)
MEASURED_TABLE_LAYOUTS = ("adaptive-v5", *EDITORIAL_LAYOUTS)
SHARED_SECTION_LAYOUTS = ("adaptive-v4", *MEASURED_TABLE_LAYOUTS)
PACKAGED_LAYOUTS = ("adaptive-v2", "adaptive-v3", *SHARED_SECTION_LAYOUTS)


class RegisteredLayout(FramedTheme):
    """Freeze a body algorithm independently of material and template revision."""

    schema_version: Literal["studio-source-design/v3"]
    body_layout: BodyLayout


class PackagedLayout(RegisteredLayout):
    """Bind the exact approved material and its versioned rendering constraints."""

    schema_version: Literal["studio-source-design/v4"]
    package_fingerprint: Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
    # Omit this key on old documents: their digest covers the original payload.
    table_policy: Literal["whole-labels/v1", "whole-labels/v2"] | None = Field(
        default=None, exclude_if=lambda value: value is None)
    emphasis_policy: Literal["word-emphasis/v1", "body-hierarchy/v1"] | None = Field(
        default=None, exclude_if=lambda value: value is None)

    @field_validator("emphasis_policy")
    @classmethod
    def check_emphasis_policy(cls, value, info):
        if value is None or info.data.get("body_layout") != GUIDED_LAYOUT:
            raise ValueError("studio_emphasis_policy_unbound")
        return value

    @field_validator("table_policy")
    @classmethod
    def check_table_policy(cls, value, info):
        if value is None or info.data.get("body_layout") not in MEASURED_TABLE_LAYOUTS:
            raise ValueError("studio_table_policy_unbound")
        if value == "whole-labels/v2" and info.data["body_layout"] != GUIDED_LAYOUT:
            raise ValueError("studio_table_policy_unbound")
        return value


class FrameColorLayout(PackagedLayout):
    """No sampled components. Only the approved body frame supplies the color pair."""
    schema_version: Literal["studio-source-design/v5"]


class SupplementalLayout(PackagedLayout):
    """Pin the exact V1 body font extension and palette origin on a new request."""
    schema_version: Literal["studio-source-design/v6"]
    body_fonts_digest: Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")]
    frame_colors: StrictBool



def selection_digest(numbers, canvas, brand: str) -> str:
    return canonical_json_sha256([list(numbers), canvas, brand])


def restore_theme(settings: dict) -> SourceTheme | None:
    """Read the frozen selection only. Never look up a newer template during replay."""
    if not isinstance(settings, dict) or not {"template_pin", "theme"} <= settings.keys():
        raise ValueError("studio_theme_unbound")
    pin, data = settings["template_pin"], settings["theme"]
    if pin is None and data is None:
        return None
    if not isinstance(pin, dict) or "templateId" not in pin or not isinstance(data, dict):
        raise ValueError("studio_theme_unbound")
    TemplatePin.model_validate(pin, strict=True)
    if "schema_version" not in data:
        return SourceTheme.model_validate(data)
    model = {"studio-source-design/v2": FramedTheme, "studio-source-design/v3": RegisteredLayout,
             "studio-source-design/v4": PackagedLayout,
             "studio-source-design/v5": FrameColorLayout,
             "studio-source-design/v6": SupplementalLayout}.get(data["schema_version"], RegisteredTheme)
    saved = model.model_validate(data)
    # The new layout has no legacy, fingerprint-free representation.
    if model is RegisteredLayout and saved.body_layout in MEASURED_TABLE_LAYOUTS:
        raise ValueError("studio_theme_unbound")
    payload = saved.model_dump(mode="json", exclude={"binding_sha256"})
    if canonical_json_sha256([pin, payload]) != saved.binding_sha256:
        raise ValueError("studio_theme_binding_mismatch")
    return saved


def _rgb(color):
    return tuple(bytes.fromhex(color[1:]))


def _mix(color, target, weight):
    return "#" + "".join(f"{round(a + (b - a) * weight):02X}"
                          for a, b in zip(_rgb(color), _rgb(target), strict=True))


def _luminance(color):
    def linear(value):
        v = value / 255
        return v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4
    r, g, b = map(linear, _rgb(color))
    return .2126 * r + .7152 * g + .0722 * b


def _first(*colors):
    return next((v.upper() for v in colors if isinstance(v, str)
                 and re.fullmatch(r"#[a-fA-F0-9]{6}", v)), None)


def _tone(color, *, dark):
    target = "#000000" if dark else "#FFFFFF"
    for step in range(11):
        candidate = _mix(color, target, step / 10)
        if (_luminance(candidate) <= .15 if dark else _luminance(candidate) >= .77):
            return candidate
    return target


def _frame_colors(frames):
    """Derive ink and emphasis only when one approved body frame proves both."""
    from services.source_content.security import secure_xml

    candidates = [a.frame for a in frames.adaptations
                  if not frames.shared_body_frame_id or a.frame.frame_id == frames.shared_body_frame_id]
    if len(candidates) != 1:
        raise ValueError("studio_theme_insufficient")
    titles, accents = set(), set()
    for element in candidates[0].elements:
        key = element.dynamic_key
        if element.kind != "text" or key not in {"title", "chapter_title", "requirement_id", "breadcrumb"}:
            continue
        node = secure_xml(element.svg.encode(), part_name="frame.svg")
        fills = {_first(part.get("fill")) for part in node.iter()
                 if isinstance(part.tag, str) and part.tag.split("}")[-1] in {"text", "tspan"}
                 and part.get("fill") is not None}
        if len(fills) != 1 or None in fills:
            continue
        color = fills.pop()
        if _luminance(color) > .45:
            continue
        if key == "title":
            titles.add(color)
        elif max(_rgb(color)) - min(_rgb(color)) >= 32:
            accents.add(color)
    accents.difference_update(titles)
    if len(titles) != 1 or len(accents) != 1:
        raise ValueError("studio_theme_insufficient")
    return titles.pop(), accents.pop()


def project_theme(style: dict, *, frame_colors=None) -> SourceTheme:
    components = sorted(style.get("components") or [], key=lambda item: -item["count"])
    tables = sorted(style.get("tables") or [], key=lambda item: -item["count"])
    ladder = style.get("type_ladder") or []

    def fill(*kinds):
        return _first(*(c.get("fill") for kind in kinds for c in components if c["kind"] == kind))

    header = _first(*(t.get("header_fill") for t in tables), fill("label", "accent_bar", "tile"))
    accent = fill("number_chip", "step", "accent_bar")
    if frame_colors is not None:
        if components or tables:
            raise ValueError("studio_theme_conflicting_sources")
        header, accent = frame_colors
    if not header or not accent or _luminance(header) > .65:
        raise ValueError("studio_theme_insufficient")
    navy = _tone(header, dark=True)
    ink = _first(*(c for t in ladder for c in (t.get("colors") or [])
                   if _first(c) and _luminance(c) < .13), _mix(navy, "#000000", .35))
    blue = _tone(fill("label", "step") or header, dark=True)
    tint = _first(*(t.get("row_header_fill") for t in tables), _mix(navy, "#FFFFFF", .89))
    panel = fill("panel", "bar")
    muted = panel if panel and _luminance(panel) >= .77 else _mix(navy, "#FFFFFF", .955)
    palette = Palette(navy=navy, blue=blue, ink=ink, tint=_tone(tint, dark=False),
                      stripe=muted, accent=accent, highlight=_mix(accent, "#FFFFFF", .86),
                      strong=_tone(accent, dark=True))
    # Preserve the measured title-to-body hierarchy within the header budget.
    sizes = [t["size_px"] for t in ladder if t.get("size_px")]
    body = next((t["body_text"]["size_px"] for t in tables
                 if (t.get("body_text") or {}).get("size_px")), None)
    size = round(20 * max(sizes) / body) if sizes and body else 34
    # Freeze the observed table cadence separately from the title palette.
    # A table header is one visual row, regardless of which body metric is in focus.
    table = None
    if tables:
        sample = tables[0]
        table = {
            "header": _tone(_first(sample.get("header_fill"), navy), dark=True),
            "body": _tone(_first(sample.get("body_fill"), "#FFFFFF"), dark=False),
            "band": _tone(_first(sample.get("band_fill"), muted), dark=False),
            "stub": _tone(_first(sample.get("row_header_fill"), tint), dark=False),
        }
    return SourceTheme(
        palette=palette, light_header=bool(panel and _luminance(panel) > .65),
        title_size=max(28, min(size, 38)), table=table,
    )


async def _load_theme(pin: dict, *, packaged=False, guided=False):
    from services.database import async_session_maker
    from services.svg_templates.catalog import admitted_template_version
    from services.svg_templates.storage import load_material

    # Release the read transaction before the director or conversion starts.
    async with async_session_maker() as session:
        version = await admitted_template_version(session, pin)
        material = await load_material(session, version)
        style = material["package"].get("component_style") or {}
        colors = None
        if packaged:
            from .design_package import build_design_package
            material = await build_design_package(session, pin, version, material, guided=guided)
            if not style.get("components") and not style.get("tables"):
                colors = _frame_colors(material.body_frames())
        projection = project_theme(style, frame_colors=colors)
        return projection, version.package["artifact_ref"]["sha256"], material, colors is not None


async def registered_theme(pin: dict) -> RegisteredTheme:
    projection, digest, _, _ = await _load_theme(pin)
    return RegisteredTheme.bind(pin, digest, projection)


async def registered_frame_theme(pin, numbers, source_canvas, brand, *, body_layout: BodyLayout,
                                 characters=()):
    from .registered_frame import prepare_frame_set

    projection, digest, material, frame_colors = await _load_theme(
        pin, packaged=body_layout in PACKAGED_LAYOUTS, guided=body_layout == GUIDED_LAYOUT)
    frames = material.body_frames() if body_layout in PACKAGED_LAYOUTS else prepare_frame_set(material)
    canvas = frames.adaptations[0].target_canvas.model_dump(mode="json", by_alias=True)
    # Native frames own their physical dimensions. Never silently stretch another grid.
    if source_canvas["logicalSize"] != canvas["logicalSize"]:
        raise ValueError("studio_frame_canvas_mismatch")
    data = {**projection.model_dump(mode="json"), "schema_version": "studio-source-design/v3",
            "body_layout": body_layout,
            "material_sha256": digest, "frame_policy": "registered",
            "selection_sha256": selection_digest(numbers, canvas, brand)}
    if body_layout in PACKAGED_LAYOUTS:
        data.update(schema_version="studio-source-design/v5" if frame_colors else "studio-source-design/v4",
                    package_fingerprint=material.fingerprint)
        if body_layout == GUIDED_LAYOUT:
            data["table_policy"] = "whole-labels/v2"
            data["emphasis_policy"] = "body-hierarchy/v1"
        elif body_layout in MEASURED_TABLE_LAYOUTS:
            data["table_policy"] = "whole-labels/v1"
        model = FrameColorLayout if frame_colors else PackagedLayout
        binding = None
        if characters:
            from .source_fonts import admission_binding
            binding = await asyncio.to_thread(admission_binding, frames, pin, characters)
            if binding is not None:
                data.update(schema_version="studio-source-design/v6",
                            body_fonts_digest=binding["digest"], frame_colors=frame_colors)
                model = SupplementalLayout
        return model(**data, binding_sha256=canonical_json_sha256([pin, data])), canvas, binding
    return RegisteredLayout(**data, binding_sha256=canonical_json_sha256([pin, data])), canvas, None


async def restore_frames(session, settings, theme, *, numbers, canvas, scope=None):
    """Resolve this revision once per operation, never the latest template or untrusted assets."""
    if not isinstance(theme, FramedTheme):
        return None
    from services.svg_templates.catalog import admitted_template_version
    from services.svg_templates.storage import load_material
    from .registered_frame import prepare_frame_set

    if (settings.get("variant") != "template" or
            selection_digest(numbers, canvas, settings["brand"]) != theme.selection_sha256):
        raise ValueError("studio_frame_selection_changed")
    version = await admitted_template_version(session, settings["template_pin"], allow_archived=True)
    if version.package["artifact_ref"]["sha256"] != theme.material_sha256:
        raise ValueError("studio_frame_material_changed")
    material = await load_material(session, version)
    if len(set(numbers)) != len(numbers):
        raise ValueError("studio_frame_selection_changed")
    if isinstance(theme, PackagedLayout):
        from .design_package import build_design_package
        package = await build_design_package(session, settings["template_pin"], version, material,
                                             expected_fingerprint=theme.package_fingerprint,
                                             guided=theme.body_layout == GUIDED_LAYOUT)
        frames = package.body_frames()
    else:
        frames = prepare_frame_set(material)
    effective = None
    if isinstance(theme, SupplementalLayout) or settings.get("body_fonts_ref") is not None:
        from .source_fonts import resolve_body_fonts
        if scope is None or not isinstance(theme, SupplementalLayout):
            raise ValueError("studio_body_font_unbound")
        effective = await resolve_body_fonts(
            session, scope, settings, frames.adaptations[0].frame.font_manifest)
    return replace(frames, numbers=tuple(numbers), theme_digest=theme.binding_sha256,
                   body_font_manifest=effective,
                   whole_labels=getattr(theme, "table_policy", None) in ("whole-labels/v1", "whole-labels/v2"),
                   align_inset_rules=getattr(theme, "table_policy", None) == "whole-labels/v2",
                   emphasis_policy=getattr(theme, "emphasis_policy", None),
                   body_layout=theme.body_layout if isinstance(theme, RegisteredLayout) else "adaptive-v1")
