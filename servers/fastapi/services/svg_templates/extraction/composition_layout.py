"""Versioned body allocation for reviewed frames. Nothing here alters source pages."""
from __future__ import annotations

from dataclasses import dataclass
import math

from .font_metrics import resolve

_FIELDS = ("kicker", "title", "lead", "takeaway")
LEGACY_EDITORIAL_REVISION = "message-and-plot/v1"
EDITORIAL_REVISION = "message-and-plot/v2"


@dataclass(frozen=True)
class Band:
    key: str
    box: tuple[int, int, int, int]
    size: float
    emphasis: bool
    padding: float | None = None


@dataclass(frozen=True)
class Layout:
    body: tuple[int, int, int, int]
    bands: tuple[Band, ...]
    basis: str


def _observed_box(case, area):
    contract = case.get("layout_contract")
    if not contract or "body_box" not in contract:
        return None
    box = contract["body_box"]
    if (contract.get("version") != "layout/v1"
            or contract.get("source_page") != case.get("source_page")
            or contract.get("active_page") != case.get("source_page")
            or not isinstance(box, list) or len(box) != 4
            or not all(type(v) in (float, int) and math.isfinite(v) for v in box)):
        raise ValueError("svg_template_layout_invalid")
    dx, dy, dw, dh = box
    if min(dx, dy) < 0 or min(dw, dh) <= 0 or dx + dw > 1 or dy + dh > 1:
        raise ValueError("svg_template_layout_invalid")
    x, y, width, height = area
    left, top = math.ceil(dx * width), math.ceil(dy * height)
    right, bottom = math.floor((dx + dw) * width), math.floor((dy + dh) * height)
    return x + left, y + top, right - left, bottom - top


def _measure(font, text, width, size):
    metrics = resolve(font["font_family"], font["font_weight"])
    if not metrics or width <= 0 or not text.strip() or len(text) > 4096:
        raise ValueError("svg_template_component_font_invalid")
    # The actual text renderer makes the final fit decision, including word breaks.
    lines = 0
    for line in text.splitlines():
        advance, left, _, right, _ = metrics.measure(line)
        lines += max(1, math.ceil((max(advance, right) - min(0, left)) * size / width))
    return math.ceil((max(1, lines) * 1.35 + .6) * size)


def _free_inside(box, region):
    x, y, w, h = box
    a, b, width, height = region
    return (x >= a and y >= b and x + w <= a + width and y + h <= b + height
            and min(w, h) > 0 and 1 <= w / h <= 4)


def _lead_width(font, text, size, available):
    """Keep a short statement on one line and balance longer statements."""
    face = resolve(font["font_family"], font["font_weight"])
    if not face or len(text) > 4096 or "\n" in text or not text.strip():
        return available
    advance = face.measure(text)[0] * size
    if advance <= available * .68 or advance >= available * 1.65:
        return available
    return min(available, math.ceil(max(available * .58, advance * .57)))


def layouts(context, area, case, page, style, floor):
    """Try bounded, deterministic variations. Only proven frame text owns a role."""
    owned = context["rendered_narrative"]
    if not isinstance(owned, (list, tuple)) or any(k not in _FIELDS for k in owned):
        raise ValueError("svg_template_narrative_invalid")
    visible = {page[key] for key in owned}
    needed = []
    for key in _FIELDS:
        value = page[key]
        if value not in visible:
            needed.append(key)
            visible.add(value)
    x, y, width, height = area
    observed = _observed_box(case, area)
    full_lead = "message_ink" in style["colors"]
    unit = min(width / 56, height / 30)
    emitted = set()
    for compact in (False, True):
        margin = max(6, round(unit * (.4 if compact else .68)))
        start, end = y, y + height
        bands = []
        for key in needed:
            # A footer that already contains a lead must not get another dark bar.
            bottom = key == "takeaway" and "lead" not in owned
            large = key == "title"
            line = max(floor, min(32 if large else 22, unit * (1.35 if large else .96)))
            if key == "kicker":
                line = max(floor, line * .83)
            size = max(floor, round(line * (.9 if compact else 1), 2))
            if key == "lead" and full_lead and not compact:
                size = max(size, min(26, round(unit * 1.2, 2)))
            padding = max(8, math.ceil(size))
            available_width = width - 2 * padding
            if key == "lead" and not full_lead and "message_surface" in style["colors"] and not compact:
                available_width = _lead_width(style["fonts"]["heading"], page[key], size, available_width)
                padding = (width - available_width) / 2
            h = _measure(style["fonts"]["heading"], page[key], available_width, size)
            h += math.ceil(size * (.2 if compact else .55))
            if key == "lead" and full_lead and not compact:
                h = max(h, math.ceil(size * 3.4))
            top = end - h if bottom else start
            bands.append(Band(key, (x, top, width, h), size, bottom, padding))
            if bottom:
                end = top - margin
            else:
                start += h + margin
        if end <= start:
            continue
        available = x, start, width, end - start
        for box, basis in ((observed, "observed"), (available, "compact" if compact else "flow")):
            if box is None or not _free_inside(box, available):
                continue
            # An observed single object's bounds are evidence, not a license
            # to squeeze new data into a small thumbnail.
            if basis == "observed" and box[2] * box[3] < width * (end - start) * .72:
                continue
            if (box, tuple(bands)) in emitted:
                continue
            emitted.add((box, tuple(bands)))
            yield Layout(box, tuple(bands), basis)
            if len(emitted) == 3:
                return


def add_bands(painter, area, layout, page):
    painter.box = list(area)
    colors = painter.colors
    labels = {}
    for band in layout.bands:
        x, y, w, h = band.box
        pad = band.padding if band.padding is not None else max(8, math.ceil(band.size))
        message = band.key == "lead" and "message_surface" in colors
        if band.emphasis:
            painter.rect(x, y, w, h, colors["section"], radius=min(20, h * .4))
        elif message:
            painter.rect(x, y, w, h, colors["message_surface"])
        elif band.key in ("lead", "takeaway"):
            painter.rect(x, y, w, h, colors["soft"])
            painter.rect(x, y, max(3, round(band.size * .2)), h, colors["section"])
        ink = colors["paper" if band.emphasis else "section"]
        if message:
            ink = colors.get("message_ink", ink)
        text = labels[band.key] = page[band.key]
        painter.text(band.key, text, [x + pad, y, w - 2 * pad, h], band.size,
                     weight=700, align="center" if band.emphasis or message else "left",
                     color=ink)
    return labels
