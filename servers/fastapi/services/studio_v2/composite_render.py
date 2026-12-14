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
from .composite_layout import arrange, body_bounds, infer_heading
from .design import _Canvas, _NoRoom, _width, _wrap


def _inside(s, box):
    return (box.x - 1 <= s["x"] and s["x"] + s["w"] <= box.x + box.w + 1
            and box.y - 1 <= s["y"] and s["y"] + s["h"] <= box.y + box.h + 1)


def _draw_header(c, page, p, brand, headline, focus):
    w, h = page.width, page.height
    margin = w * .035
    title = max(page.heading, key=lambda s: (s["w"], s["y"]))
    source = _plain(title["text"])
    subtitle = "   ".join(_plain(s["text"]) for s in page.heading if s is not title)
    if headline and headline != source:
        subtitle = "   ".join(filter(None, (subtitle, source)))
    usable = w * .74
    # Budget the original heading separately when the director adds a headline.
    sub_lines = _wrap(subtitle, 16, True, usable, 5) if subtitle else []
    sub_h = 22 * len(sub_lines) if sub_lines is not None else 110
    main = headline or source
    main_h = 50 if _width(main, 27, True) <= usable and "\n" not in main else 72
    bar = max(h * .093, sub_h + main_h + 12)
    c.rect(0, 0, w, bar, p.navy)
    c.parts.append(f'<path d="M {w*.86} 0 L {w} 0 L {w} {bar} L {w*.79} {bar} Z" fill="{p.blue}"/>')
    if subtitle:
        c.text(subtitle, margin, 6, usable, sub_h, 16,
               p.accent if any(s["id"] == focus for s in page.heading) else p.tint,
               lines=5, minimum=14)
    c.text(main, margin, 6 + sub_h, usable, bar - sub_h - 12, 36,
           "#FFFFFF", lines=2, minimum=17)
    label = brand or f"{page.number:02d}"
    c.text(label, w * .84, 0, w * .125, bar, 24, "#FFFFFF", True, "end", lines=3, minimum=14)
    if page.lead:
        lead = _plain(page.lead["text"])
        y, width = bar + 10, w - 2 * margin
        lines = _wrap(lead, 18, True, width - 36, 6)
        height = max(h * .073, 12 + 24 * (len(lines) if lines else 6))
        c.rect(margin, y, width, height, p.stripe)
        c.rect(margin, y, 5, height, p.accent if page.lead["id"] == focus else p.blue)
        c.text(lead, margin + 18, y + 4, width - 36, height - 8, 20,
               p.ink, True, "start", lines=6, minimum=14)
        return y + height + 12
    return bar + 12


def _sparse(c, page, p, focus):
    """Give a short, single-column text slide a typographic hierarchy."""
    body = [s for s in page.elements if s.get("role") != "footer"]
    texts = sorted((s for s in body if s["kind"] == "text"), key=lambda s: s["y"])
    if (page.heading or page.grids or not 1 <= len(texts) <= 4
            or any(s["kind"] in {"chart", "image"} or s.get("connector") for s in body)
            or any(s["w"] < page.width * .4 or s.get("fill") for s in texts)
            or any(a["y"] + a["h"] > b["y"] + 1 for a, b in zip(texts, texts[1:]))):
        return set()
    x, width = page.width * .095, page.width * .81
    area = page.height * .76
    for scale in range(100, 34, -5):
        blocks = []
        for i, s in enumerate(texts):
            value = _plain(s["text"])
            emphasis = not i or s["id"] == focus or (i == 1 and len(value) < 32)
            size = max(14, round((44 if not i else 32 if emphasis else 22) * scale / 100))
            lines = _wrap(value, size, emphasis, width, int(area / (size * 1.32)))
            if not lines:
                break
            blocks.append((value, size, emphasis, len(lines) * size * 1.32 + 1, len(lines)))
        else:
            gap = page.height * .032
            height = sum(b[3] for b in blocks) + gap * (len(blocks) - 1)
            if height <= area:
                y = (page.height - height) / 2
                c.rect(0, 0, page.width, page.height, p.tint)
                c.rect(x, y - gap, width * .12, 6, p.blue)
                for i, (value, size, emphasis, h, lines) in enumerate(blocks):
                    ink = p.navy if not i else p.strong if emphasis else p.ink
                    c.text(value, x, y, width, h, size, ink, emphasis, lines=lines, minimum=14)
                    y += h + gap
                return {s["id"] for s in body}
    return set()


def _foreground(c, page, p, item, bounds, backgrounds, focus):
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
    if y > page.height * .86 and w > page.width * .6 and not dark:
        c.rect(x, y, w, h, p.navy)
        color, strong = "#FFFFFF", True
    anchor = "start" if section or (w > page.width * .39 and len(text) <= 36 and not dark and y < page.height * .86) else "middle"
    if w < 6 or h < 18.48:
        raise LayoutError("Text slot smaller than readable size")
    lines = max(1, int(h / 18.48))
    px = 30 if metric else 20 if section else 18 if strong else 16
    if "\n" not in text and len(text) <= 14 and _width(text, 14, strong) <= w - 4:
        lines = 1
    try:
        c.text(text, x + 2, y, w - 4, h, px, color, strong, anchor, lines=lines, minimum=14)
    except _NoRoom as exc:
        raise LayoutError(f"Insufficient text space for {item['id']}") from exc


def render_composition(page: Composition, *, palette=Palette(), brand="",
                       design: dict | None = None) -> dict:
    design = design or {}
    headline = _plain(design.get("headline") or "")
    focus = design.get("focus")
    page = infer_heading(page)
    c = _Canvas(page.width, page.height)
    w, h = page.width, page.height
    c.rect(0, 0, w, h, "#FFFFFF")
    top = _draw_header(c, page, palette, brand, headline, focus) if page.heading else 0
    bounds, top, end = body_bounds(page, top)
    used = _sparse(c, page, palette, focus)
    if not used:
        used = paint_diagram(c, page, palette, bounds, focus, design.get("flow", False), body_top=top)
    remaining = [s for s in page.elements if s["id"] not in used]
    bounds, grids = arrange(page, remaining, bounds, top, end)
    backgrounds = []
    for item in remaining:
        if item["kind"] not in ("shape", "line", "text"):
            continue
        if any(_inside(item, grid) for grid in page.grids):
            continue
        x, y, width, height = bounds(item)
        if item["kind"] == "line" or item.get("connector") or min(width, height) < 1:
            if y >= top - 1 and y + height <= h:
                c.line(x, y, x + width, y + height, "#7194B8", 1.6)
            continue
        if y + height <= top or y >= h or x >= w or x + width <= 0:
            continue
        width, height = min(w, x + width) - max(0, x), min(h, y + height) - max(top, y)
        x, y = max(0, x), max(top, y)
        primitive = item.get("primitive")
        outlined = (not item.get("fill") and item.get("group_id")
                    and primitive in {"rect", "roundRect", "ellipse"})
        if not item.get("fill") and not outlined:
            continue
        fill = _color(item.get("fill"), palette)
        if fill == "#FFFFFF" and not outlined:
            if width * height >= w * h * .06:
                continue
            fill = palette.stripe
        if primitive in {"rightArrow", "leftArrow", "chevron"}:
            tip = min(width * .32, height * .5)
            inset = tip if primitive == "chevron" else 0
            left, right = x, x + width
            if primitive == "leftArrow":
                left, right, tip = right, left, -tip
            c.parts.append(f'<path d="M {left} {y} L {right-tip} {y} '
                           f'L {right} {y+height/2} L {right-tip} {y+height} '
                           f'L {left} {y+height} L {left+inset} {y+height/2} Z" fill="{fill}"/>')
        elif primitive == "ellipse" or outlined:
            attr = f'fill="{fill}"' if not outlined else f'fill="none" stroke="{palette.blue}"'
            if primitive == "ellipse":
                c.parts.append(f'<ellipse cx="{x+width/2}" cy="{y+height/2}" '
                               f'rx="{width/2}" ry="{height/2}" {attr}/>')
            else:
                c.parts.append(f'<rect x="{x}" y="{y}" width="{width}" height="{height}" {attr}/>')
            if outlined:
                continue
        else:
            c.rect(x, y, width, height, fill)
        backgrounds.append((x, y, width, height, fill))

    for s in remaining:
        if s["kind"] == "image":
            _picture(c, s, bounds(s))
        elif s["kind"] == "text":
            _foreground(c, page, palette, s, bounds(s), backgrounds, focus)

    for i, (grid, y, height) in enumerate(grids):
        paint_table(c, palette, grid, i, y, height)
    charts = [s for s in page.elements if s["kind"] == "chart"]
    for i, s in enumerate(charts):
        x, y, width, height = bounds(s)
        paint_ring(c, palette, s, i, (x, y, width, height))

    if (brand or not page.heading) and not any(
            s["y"] + s["h"] >= h * .96 and s["x"] <= w * .55 and s["x"] + s["w"] >= w * .45
            for s in page.elements if s["kind"] in {"text", "image"}):
        c.text(str(page.number), w * .45, h * .965, w * .10, h * .03, 14,
               palette.ink, True, "middle", minimum=14)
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
