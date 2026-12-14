"""Project a published component style onto the source deck's own canvas."""
from __future__ import annotations

from dataclasses import dataclass
import re

from .composite_objects import Palette


@dataclass(frozen=True)
class SourceTheme:
    palette: Palette
    light_header: bool
    title_size: int
    table: dict[str, str] | None = None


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


def project_theme(style: dict) -> SourceTheme:
    components = sorted(style.get("components") or [], key=lambda item: -item["count"])
    tables = sorted(style.get("tables") or [], key=lambda item: -item["count"])
    ladder = style.get("type_ladder") or []

    def fill(*kinds):
        return _first(*(c.get("fill") for kind in kinds for c in components if c["kind"] == kind))

    header = _first(*(t.get("header_fill") for t in tables), fill("label", "accent_bar", "tile"))
    accent = fill("number_chip", "step", "accent_bar")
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
    return SourceTheme(palette, bool(panel and _luminance(panel) > .65), max(28, min(size, 38)), table)


async def registered_theme(pin: dict) -> SourceTheme:
    from services.database import async_session_maker
    from services.svg_templates.catalog import admitted_template_version
    from services.svg_templates.storage import load_material

    # Release the read transaction before the director or conversion starts.
    async with async_session_maker() as session:
        version = await admitted_template_version(session, pin)
        material = await load_material(session, version)
        return project_theme(material["package"].get("component_style") or {})
