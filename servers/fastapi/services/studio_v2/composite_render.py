"""Reflow a source composition on its own canvas, using Studio typography."""
from __future__ import annotations

from xml.etree import ElementTree as ET

from services.generation_core.drivers.svg.native_declarations import (
    bind_native_declarations,
    extract_native_declarations,
)
from utils.svg_validation import validate_svg

from .composition import Composition, LayoutError
from .composite_flow import paint_diagram
from .composite_objects import Palette, _color, _picture, _plain, paint_ring, paint_table
from .design import _Canvas, _NoRoom, _width


def _inside(s, box):
    return (box.x - 1 <= s["x"] and s["x"] + s["w"] <= box.x + box.w + 1
            and box.y - 1 <= s["y"] and s["y"] + s["h"] <= box.y + box.h + 1)


def _draw_header(c, page, p, brand, headline, focus):
    w, h = page.width, page.height
    margin, bar = w * .035, h * .13
    c.rect(0, 0, w, bar, p.navy)
    c.parts.append(f'<path d="M {w*.86} 0 L {w} 0 L {w} {bar} L {w*.79} {bar} Z" fill="{p.blue}"/>')
    title = max(page.heading, key=lambda s: s["w"])
    source = _plain(title["text"])
    subtitle = "   ".join(_plain(s["text"]) for s in page.heading if s is not title)
    if headline and headline != source:
        subtitle = "   ".join(filter(None, (subtitle, source)))
    usable = w * .74
    c.text(subtitle, margin, bar * .04, usable, bar * .31, 16,
           p.accent if any(s["id"] == focus for s in page.heading) else p.tint,
           lines=2, minimum=11)
    c.text(headline or source, margin, bar * .35, usable, bar * .62, 36,
           "#FFFFFF", lines=2, minimum=17)
    label = brand or f"{page.number:02d}"
    c.text(label, w * .84, 0, w * .125, bar, 24, "#FFFFFF", True, "end", lines=2, minimum=12)
    if page.lead:
        y, height = h * .145, h * .085
        c.rect(margin, y, w - 2 * margin, height, p.stripe)
        c.rect(margin, y, 5, height, p.accent if page.lead["id"] == focus else p.blue)
        c.text(_plain(page.lead["text"]), margin + 18, y, w - 2 * margin - 36, height, 20,
               p.ink, True, "start", lines=3, minimum=13)


def _foreground(c, page, p, item, bounds, backgrounds, pictures, focus):
    x, y, w, h = bounds
    text = _plain(item["text"])
    if not text:
        return
    cx, cy = x + w / 2, y + h / 2
    boxes = [b for b in backgrounds if b[0] <= cx <= b[0] + b[2] and b[1] <= cy <= b[1] + b[3]]
    bg = min(boxes, key=lambda b: b[2] * b[3])[-1] if boxes else "#FFFFFF"
    section = w > page.width * .25 and any(
        0 <= x - bx - bw < 14 and by <= cy <= by + bh and bw < page.width * .05
        and shade in (p.navy, p.blue) for bx, by, bw, bh, shade in backgrounds)
    dark = bg in (p.navy, p.blue, p.strong)
    color = "#FFFFFF" if dark else p.strong if bg == p.highlight else p.ink
    metric = len(text) <= 7 and h >= 45 and any(ch.isdigit() for ch in text)
    selected = item["id"] == focus
    if selected:
        color = p.accent if dark else p.strong
    strong = selected or section or dark or bg == p.highlight or metric or h >= page.height * .065
    if y > page.height * .86 and w > page.width * .6:
        c.rect(page.width * .035, y, page.width * .93, h, p.navy)
        color, strong = "#FFFFFF", True
    # Reserve the left icon gutter before computing text fit.
    inset = max((ix + iw + 6 - x for ix, iy, iw, ih in pictures
                 if x - 1 <= ix < x + w * .32 and ix + iw < x + w / 2 and iy <= cy <= iy + ih),
                default=0)
    x, w = x + inset, w - inset - (6 if inset else 0)
    anchor = "start" if section or (w > page.width * .39 and len(text) <= 36 and not dark and y < page.height * .86) else "middle"
    if w < 6 or h < 12:
        raise LayoutError("Text slot smaller than readable size")
    lines = max(1, min(5, int(h / 13.2)))
    px = 30 if metric else 20 if section else 18 if strong else 16
    if "\n" not in text and len(text) <= 14 and _width(text, 14, strong) <= w - 4:
        lines = 1
    try:
        c.text(text, x + 2, y, w - 4, h, px, color, strong, anchor, lines=lines, minimum=10)
    except _NoRoom as exc:
        raise LayoutError(f"Insufficient text space for {item['id']}") from exc


def render_composition(page: Composition, *, palette=Palette(), brand="",
                       design: dict | None = None) -> dict:
    design = design or {}
    headline = _plain(design.get("headline") or "")
    focus = design.get("focus")
    c = _Canvas(page.width, page.height)
    w, h = page.width, page.height
    c.rect(0, 0, w, h, "#FFFFFF")
    if page.heading:
        _draw_header(c, page, palette, brand, headline, focus)

    def vertical(y):
        if not page.lead:
            return y
        start = page.lead["y"] + page.lead["h"]
        end = h * .90
        # Allocate the space saved by the new header to the dense body only.
        if not start <= y < end:
            return y
        return end - (end - y) * (end - .235 * h) / (end - start)

    def bounds(s):
        y = vertical(s["y"])
        return s["x"], y, s["w"], vertical(s["y"] + s["h"]) - y

    used = paint_diagram(c, page, palette, bounds, focus, design.get("flow", False))
    remaining = [s for s in page.elements if s["id"] not in used]
    pictures = [bounds(s) for s in remaining if s["kind"] == "image"]
    backgrounds = []
    for item in remaining:
        if item["kind"] not in ("shape", "line", "text"):
            continue
        if any(_inside(item, grid) for grid in page.grids):
            continue
        x, y, width, height = bounds(item)
        if item["kind"] == "line" or min(width, height) < 1:
            c.line(x, y, x + width, y + height, "#7194B8", 1.6)
            continue
        if not item.get("fill"):
            continue
        if page.heading and y < h * (.235 if page.lead else .13):
            continue
        fill = _color(item["fill"], palette)
        if fill == "#FFFFFF":
            if width * height >= w * h * .06:
                continue
            fill = palette.stripe
        c.rect(x, y, width, height, fill)
        backgrounds.append((x, y, width, height, fill))

    for s in remaining:
        if s["kind"] == "image":
            _picture(c, s, bounds(s))
        elif s["kind"] == "text":
            _foreground(c, page, palette, s, bounds(s), backgrounds, pictures, focus)

    for i, g in enumerate(page.grids):
        top = vertical(g.y)
        bottom = vertical(g.y + g.h)
        # Reclaim only the free gap between a dense grid and its neighbours.
        desired = len(g.rows) * 14 * 1.33
        if bottom - top < desired:
            adjacent = [s for s in page.elements if s["kind"] in {"text", "image", "chart"}
                        and s["x"] < g.x + g.w and s["x"] + s["w"] > g.x]
            above = max((vertical(s["y"] + s["h"]) for s in adjacent
                         if s["y"] + s["h"] <= g.y), default=top)
            below = min((vertical(s["y"]) for s in adjacent
                         if s["y"] >= g.y + g.h), default=bottom)
            for other in page.grids:
                if other is g or other.x >= g.x + g.w or other.x + other.w <= g.x:
                    continue
                if other.y + other.h <= g.y:
                    above = max(above, (vertical(other.y + other.h) + top) / 2)
                elif other.y >= g.y + g.h:
                    below = min(below, (bottom + vertical(other.y)) / 2)
            room_up = max(0, top - above - 4)
            room_down = max(0, below - 4 - bottom)
            extra = desired - (bottom - top)
            up = min(room_up, max(extra / 2, extra - room_down))
            top -= up
            bottom += min(room_down, extra - up)
        paint_table(c, palette, g, i, top, bottom - top)
    charts = [s for s in page.elements if s["kind"] == "chart"]
    for i, s in enumerate(charts):
        x, y, width, height = bounds(s)
        right = min((z["x"] for z in page.elements if z["kind"] == "text"
                     and z["x"] > x + width / 2 and y < vertical(z["y"]) < y + height),
                    default=w)
        pad = min(width * .06, 18)
        paint_ring(c, palette, s, i, (x + pad, y, min(width, right - x - 8) - pad, height))

    if not any(s["kind"] == "text" and s["y"] >= h * .95 for s in page.elements):
        c.text(str(page.number), w * .45, h * .965, w * .10, h * .03, 14,
               palette.ink, True, "middle", minimum=10)
    # Extract the native evidence from the exact same tree as the SVG preview.
    tree = ET.fromstring("".join(c.parts) + "</svg>")
    declarations = extract_native_declarations(tree)
    for el in tree.iter():
        el.tag = el.tag.removeprefix("{http://www.w3.org/2000/svg}")
        el.attrib.pop("data-native-chart", None)
        el.attrib.pop("data-native-table", None)
    tree.set("xmlns", "http://www.w3.org/2000/svg")
    svg = ET.tostring(tree, encoding="unicode")
    validate_svg(svg, width=w, height=h)
    result = {"svg_content": svg, "number": page.number, "minimum_px": c.min_size,
              "expected_objects": len(charts) + len(page.grids)}
    bind_native_declarations(result, svg, declarations)
    return result
