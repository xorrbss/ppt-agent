"""Measured running text and footer slots outside the registered diagram region."""
from __future__ import annotations

from math import ceil

from .composite_objects import _plain
from .composition import LayoutError


def _backplate(shape, item):
    """A separate solid underlay can belong to the same line of source text."""
    if (shape["kind"] != "shape" or not shape.get("fill") or shape.get("geometry")
            or shape.get("primitive") not in {None, "rect", "roundRect"}):
        return False
    return (abs(shape["y"] - item["y"]) <= 1 and abs(shape["h"] - item["h"]) <= 1
            and shape["x"] <= item["x"] + 1
            and shape["x"] + shape["w"] >= item["x"] + item["w"] - 1
            and shape["w"] <= item["w"] * 1.15 + 2)


def _height(canvas, text, size, width, bold):
    lines = canvas.wrap(text, size, bold, width, 100)
    if not lines:
        raise LayoutError("Registered band cannot fit the source text")
    return ceil(len(lines) * size * 1.32), len(lines)


def _context(canvas, items, left, top, width, palette, size, gap):
    """Pack short chapter and section fragments inline, retaining their reading order."""
    x = left
    height = 0
    for item in items:
        text = _plain(item["text"])
        if not text:
            continue
        w = min(width, ceil(max(canvas.advance(part, size, True) for part in text.split("\n"))) + 1)
        if x + w > left + width:
            top += height
            height = 0
            x = left
        h, lines = _height(canvas, text, size, w, True)
        if x != left:
            canvas.line(x-gap, top+4, x-gap, top+size, palette.blue, 1)
        canvas.text(text, x, top, w, h, size, palette.navy, lines=lines, minimum=size)
        height = max(height, h)
        x += w + 2*gap
    return top + height


def _strip(canvas, items, left, edge, width, size, gap, ink, fill=None, *, bottom=False):
    """Measure with the registered face before committing either edge of the body."""
    values = [text for s in items if (text := _plain(s["text"]))]
    if not values:
        return edge
    inset = 2*gap if fill else 0
    measured = [_height(canvas, text, size, width-2*inset, True) for text in values]
    padding = gap if fill else 0
    height = sum(h for h, _ in measured) + padding*2
    top = edge-height if bottom else edge
    if fill:
        canvas.rect(left, top, width, height, fill)
    y = top + padding
    for text, (h, lines) in zip(values, measured):
        canvas.text(text, left+inset, y, width-2*inset, h, size, ink,
                    anchor="middle" if fill else "start", lines=lines, minimum=size)
        y += h
    return top-gap if bottom else top+height+gap


def _footer(canvas, items, page, region, palette, gap):
    """Place footer text and logos on their original side; keep picture aspect ratios."""
    left, top, right, end = region
    if not items:
        return end, []
    width = right-left
    target = max(19, round((end-top)*.032))
    slots = []
    for item in sorted(items, key=lambda s: s["x"] + s["w"]/2):
        if item["kind"] == "image":
            if min(item["h"], item["w"]) <= 0:
                raise LayoutError("Invalid footer image extent")
            h = min(target, max(1, round(item["h"])))
            w = max(1, round(h * item["w"]/item["h"]))
        else:
            value = _plain(item["text"])
            if not value:
                continue
            w = min(width, ceil(max(canvas.advance(t, 14, False) for t in value.split("\n"))) + 1)
            h, _ = _height(canvas, value, 14, w, False)
        center = left + width * (item["x"] + item["w"]/2) / page.width
        slots.append((item, center, w, h))
    if not slots:
        return end, []
    room = sum(w for _, _, w, _ in slots) + gap * (len(slots)-1)
    if room > width:
        raise LayoutError("Footer content exceeds registered width")
    height = max(h for _, _, _, h in slots)
    cursor = left
    pictures = []
    for item, center, w, h in slots:
        x = min(right-room, max(cursor, round(center-w/2)))
        y = end-height + (height-h)//2
        if item["kind"] == "image":
            pictures.append((item, (x, y, w, h)))
        else:
            canvas.text(_plain(item["text"]), x, y, w, h, 14, palette.ink, False,
                        lines=100, minimum=14)
        cursor = x+w+gap
        room -= w+gap
    return end-height-gap, pictures


def reserve_bands(canvas, page, fields, omitted, palette, *, running=()):
    left, top, right, end = canvas.region
    width = right-left
    gap = max(4, round((end-top)*.009))
    unit = max(14, min(18, round(min(width/74, (end-top)/40))))
    groups = {key: list(fields.get(key, ())) for key in ("subtitle", "title", "lead", "takeaway")}
    assigned = {s["id"] for group in groups.values() for s in group}
    # Keep any header context which was not a candidate for a dynamic frame field.
    groups["subtitle"].extend(s for s in page.heading if s["id"] not in assigned)
    if page.lead and page.lead["id"] not in assigned:
        groups["lead"].append(page.lead)
    footers = [s for s in page.elements if s.get("role") == "footer"
               and s["kind"] in {"text", "image"} and s["id"] not in assigned and s["id"] not in omitted]
    reserved = {s["id"] for group in groups.values() for s in group}
    reserved.update(s["id"] for s in footers)
    # A matching blank bar is replaced by the strip or the frame, never left in the diagram.
    plates = set()
    for item in groups["lead"] + groups["takeaway"]:
        matches = [s for s in page.elements if _backplate(s, item)]
        if len(matches) == 1:
            plates.add(matches[0]["id"])
    reserved.update(omitted, plates)
    remaining = tuple(s for s in page.elements if s["id"] not in reserved)
    for key, items in groups.items():
        groups[key] = [s for s in items if s["id"] not in omitted]
    end, pictures = _footer(canvas, footers, page, canvas.region, palette, gap)
    if groups["subtitle"] or running:
        content_width = width - 2*gap
        identity = "   ".join(_plain(s["text"]) for s in running)
        title_width = content_width
        bottom = top
        if identity:
            size = max(14, unit - 2)
            available = min(content_width * (.43 if groups["subtitle"] else 1),
                            ceil(canvas.advance(identity, size, False)) + 1)
            lines = canvas.wrap(identity, size, False, available, 100)
            if not lines:
                raise LayoutError("Inherited header cannot fit the registered band")
            h = ceil(len(lines) * size * 1.32)
            canvas.text(identity, right-gap-available, top, available, h, size, palette.blue,
                        False, "end", lines=len(lines), minimum=size)
            title_width -= available + 2*gap
            bottom = top + h
        if groups["subtitle"]:
            bottom = max(bottom, _context(canvas, groups["subtitle"], left+gap, top,
                                          title_width, palette, unit, gap))
        top = bottom + gap
    top = _strip(canvas, groups["title"], left+gap, top, width-2*gap, unit+7, gap, palette.navy)
    top = _strip(canvas, groups["lead"], left, top, width, unit+4, gap, palette.ink, palette.tint)
    end = _strip(canvas, groups["takeaway"], left, end, width, unit+2, gap, "#FFFFFF",
                 palette.tint if palette.navy == "#FFFFFF" else palette.navy, bottom=True)
    if top >= end:
        raise LayoutError("Registered bands exceed the available body")
    return remaining, (left, top, right, end), pictures
