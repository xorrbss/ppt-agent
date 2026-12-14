"""Reflow a source composition on its own canvas, using Studio typography."""
from __future__ import annotations

import base64
from xml.etree import ElementTree as ET

from services.generation_core.drivers.svg.native_declarations import (
    bind_native_declarations,
    extract_native_declarations,
)
from utils.svg_validation import validate_svg

from .composition import Composition, LayoutError
from .composite_objects import Palette, paint_ring, paint_table
from .design import _Canvas, _NoRoom, _width


def _color(value, palette):
    if not value or value == "#FFFFFF":
        return "#FFFFFF"
    r, g, b = bytes.fromhex(value.lstrip("#"))
    if r > b + 10:
        return palette.highlight if g >= 170 else palette.strong
    if max(r, g, b) < 155:
        return palette.navy
    if r < 105:
        return palette.blue
    return palette.tint if r < 241 else palette.stripe


def _inside(s, box):
    return (box.x - 1 <= s["x"] and s["x"] + s["w"] <= box.x + box.w + 1
            and box.y - 1 <= s["y"] and s["y"] + s["h"] <= box.y + box.h + 1)


def _picture(c, source, bounds):
    if source["mime"] not in {"image/png", "image/jpeg", "image/gif", "image/webp"}:
        raise LayoutError("Unsupported picture type")
    x, y, w, h = map(round, bounds)
    if min(x, y) < 0 or min(w, h) <= 0 or x + w > c.width or y + h > c.height:
        raise LayoutError("Picture outside the visible canvas")
    data = base64.b64encode(source["blob"]).decode("ascii")
    c.parts.append(f'<image x="{x}" y="{y}" width="{w}" height="{h}" '
                   f'preserveAspectRatio="xMidYMid meet" href="data:{source["mime"]};base64,{data}"/>')


def _plain(value):
    return value.replace("\v", "\n").replace("\t", "    ").strip()


def _draw_header(c, page, p, brand):
    w, h = page.width, page.height
    margin, bar = w * .03, h * .13
    c.rect(0, 0, w, bar, p.navy)
    c.parts.append(f'<path d="M {w*.81} 0 L {w} 0 L {w} {bar} L {w*.75} {bar} Z" fill="{p.blue}"/>')
    title = max(page.heading, key=lambda s: s["w"])
    path = "   ".join(_plain(s["text"]) for s in page.heading if s is not title)
    c.text(path, margin, bar * .07, w * .71, bar * .27, 16, "#B7DFFF", minimum=11)
    c.text(_plain(title["text"]), margin, bar * .30, w * .71, bar * .66, 33,
           "#FFFFFF", lines=2, minimum=17)
    label = brand or f"{page.number:02d}"
    c.text(label, w * .81, 0, w * .16, bar, 24, "#FFFFFF", True, "end", minimum=12)
    y, height = h * .15, h * .085
    c.rect(margin, y, w - 2 * margin, height, p.stripe)
    c.rect(margin, y, 5, height, p.blue)
    c.text(_plain(page.lead["text"]), margin + 18, y, w - 2 * margin - 36, height, 20,
           p.ink, True, "start", lines=3, minimum=13)


def _foreground(c, page, p, item, bounds, backgrounds, pictures):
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
    strong = section or dark or bg == p.highlight or metric or h >= page.height * .065
    if y > page.height * .86 and w > page.width * .6:
        c.rect(page.width * .03, y, page.width * .94, h, p.navy)
        color, strong = "#FFFFFF", True
    # Reserve the left icon gutter before computing text fit.
    inset = max((ix + iw + 6 - x for ix, iy, iw, ih in pictures
                 if x - 1 <= ix < x + w * .32 and ix + iw < x + w / 2 and iy <= cy <= iy + ih),
                default=0)
    x, w = x + inset, w - inset - (6 if inset else 0)
    anchor = "start" if section or (w > page.width * .39 and len(text) <= 36 and not dark) else "middle"
    if w < 6 or h < 12:
        raise LayoutError("Text slot smaller than readable size")
    lines = max(1, min(5, int(h / 13.2)))
    px = 28 if metric else 19 if section else 18 if strong else 16
    if "\n" not in text and len(text) <= 14 and _width(text, 14, strong) <= w - 4:
        lines = 1
    try:
        c.text(text, x + 2, y, w - 4, h, px, color, strong, anchor, lines=lines, minimum=10)
    except _NoRoom as exc:
        raise LayoutError(f"Insufficient text space for {item['id']}") from exc


def render_composition(page: Composition, *, palette=Palette(), brand="") -> dict:
    c = _Canvas(page.width, page.height)
    w, h = page.width, page.height
    c.rect(0, 0, w, h, "#FFFFFF")
    if page.lead:
        _draw_header(c, page, palette, brand)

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

    pictures = [bounds(s) for s in page.elements if s["kind"] == "image"]
    backgrounds = []
    for item in page.elements:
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
        if page.lead and y < h * .235:
            continue
        fill = _color(item["fill"], palette)
        if fill == "#FFFFFF" and width * height < w * h * .06:
            fill = palette.stripe
        c.rect(x, y, width, height, fill)
        backgrounds.append((x, y, width, height, fill))

    for s in page.elements:
        if s["kind"] == "image":
            _picture(c, s, bounds(s))
        elif s["kind"] == "text":
            _foreground(c, page, palette, s, bounds(s), backgrounds, pictures)

    for i, g in enumerate(page.grids):
        top = vertical(g.y)
        paint_table(c, palette, g, i, top, vertical(g.y + g.h) - top)
    charts = [s for s in page.elements if s["kind"] == "chart"]
    for i, s in enumerate(charts):
        x, y, width, height = bounds(s)
        right = min((z["x"] for z in page.elements if z["kind"] == "text"
                     and z["x"] > x + width / 2 and y < vertical(z["y"]) < y + height),
                    default=w)
        pad = min(width * .06, 18)
        paint_ring(c, palette, s, i, (x + pad, y, min(width, right - x - 8) - pad, height))

    if not any(s["kind"] == "text" and s["y"] >= h * .95 for s in page.elements):
        c.text(str(page.number), w * .45, h * .965, w * .10, h * .03, 12,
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
