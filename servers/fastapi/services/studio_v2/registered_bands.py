"""Measured running text and footer slots outside the registered diagram region."""
from __future__ import annotations

from math import ceil
from xml.etree import ElementTree as ET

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


def _editorial_fit(canvas, values, measured, width, size, gap, bottom):
    """Prefer an inset takeaway and larger type without adding a line."""
    for margin in ((round(width * .04), gap, 0) if bottom else (0,)):
        available = width - 2 * margin - 4 * gap
        if available <= 0:
            continue
        for px in range(size + (1 if bottom else 2), size - 1, -1):
            candidate = [(ceil(count * px * 1.32), count) for _, count in measured]
            if sum(h for h, _ in candidate) > sum(h for h, _ in measured) + gap:
                continue
            if all(canvas.wrap(text, px, True, available, count)
                   for text, (_, count) in zip(values, measured)):
                return margin, px, candidate
    return 0, size, measured


def _lead_rows(canvas, source, text, width, height, size):
    """Preserve explicit hard breaks and the original measured footprint."""
    lines = text.split("\n")
    if len(lines) != 2 or not all(line.strip() for line in lines):
        return None
    guide = canvas.guide
    base = canvas.source_body_size
    ratio = guide.scale or ((source.get("font_px") or size) / base if base else 1.2)
    support = max(16, min(size - 2, round(size / max(1.1, ratio))))
    space = min(round((canvas.region[3] - canvas.region[1]) * (guide.heading_gap or 0)), 6)
    for smaller in range(support, 15, -1):
        h1, h2 = ceil(size * 1.32), ceil(smaller * 1.32)
        if (h1 + h2 <= height and canvas.wrap(lines[0], size, True, width, 1)
                and canvas.wrap(lines[1], smaller, False, width, 1)):
            return ((lines[0], size, h1, True), (lines[1], smaller, h2, False)), min(space, height-h1-h2)
    return None


def _strip(canvas, items, left, edge, width, size, gap, ink, fill=None, *,
           bottom=False, vertical=None, editorial=False, compact=False, lead_palette=None):
    """Measure with the registered face before committing either edge of the body."""
    values = [text for s in items if (text := _plain(s["text"]))]
    if not values:
        return edge
    inset = 2*gap if fill else 0
    measured = [_height(canvas, text, size, width-2*inset, True) for text in values]
    spacing, padding = vertical if vertical is not None else (gap, gap)
    # Dense pages retain the entire measured body and shared logo clearance.
    if editorial and fill and not compact:
        margin, size, measured = _editorial_fit(
            canvas, values, measured, width, size, gap, bottom)
        left += margin
        width -= 2 * margin
    if not fill:
        padding = 0
    height = sum(h for h, _ in measured) + padding*2
    top = edge-height if bottom else edge
    if fill:
        canvas.rect(left, top, width, height, fill)
        if editorial and bottom:
            # Use the bounds-checked rectangle and keep corners inside the text inset.
            bar = ET.fromstring(canvas.parts[-1])
            bar.set("rx", f"{min(height * .32, inset):.2f}")
            canvas.parts[-1] = ET.tostring(bar, encoding="unicode")
    y = top + padding
    for text, (h, lines) in zip(values, measured):
        start = len(canvas.parts)
        guided = editorial and lead_palette and getattr(canvas, "guide", None) and len(items) == 1
        rows = _lead_rows(canvas, items[0], text, width-2*inset, h, size) if guided else None
        if rows:
            from utils.color_contrast import readable_ink
            entries, space = rows
            offset = y + (h - sum(row[2] for row in entries) - space) / 2
            for line, px, pitch, bold in entries:
                color = readable_ink(fill, ink if bold else lead_palette.ink, dark=lead_palette.navy)
                canvas.text(line, left+inset, offset, width-2*inset, pitch, px, color, bold, minimum=px)
                offset += pitch + space
        else:
            canvas.text(text, left+inset, y, width-2*inset, h, size, ink,
                        anchor="middle" if fill and not guided else "start", lines=lines, minimum=size)
        if editorial and lead_palette and len(items) == 1:
            from .registered_emphasis import color_lead

            canvas.parts[start:] = color_lead(
                canvas.parts[start:], items[0], lead_palette, fill, ink,
                word_emphasis=bool(guided and canvas.word_emphasis))
        y += h
    return top-spacing if bottom else top+height+spacing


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


def _shared_footer(canvas, pictures, takeaway, size, gap, padding):
    """Reserve the clear span between the original logo slots without adding lines."""
    left, top, right, end = canvas.region
    middle = (left + right) / 2
    start, stop = left, right
    for _, (x, _, w, _) in pictures:
        if x+w <= middle:
            start = max(start, x+w+2*gap)
        elif x >= middle:
            stop = min(stop, x-2*gap)
        else:
            return None

    text = _plain(takeaway["text"])
    width = stop-start
    if not text or not start < middle < stop or width <= 4*gap:
        return None
    height, count = _height(canvas, text, size, right-left-4*gap, True)
    lines = canvas.wrap(text, size, True, width-4*gap, count)
    if not lines or len(lines) != count:
        return None

    band = height + 2*padding
    if band >= end-top or any(h > band-2 for _, (_, _, _, h) in pictures):
        return None
    centered = [(item, (x, end-band+(band-h)//2, w, h))
                for item, (x, _, w, h) in pictures]
    return start, width, centered


def reserve_bands(canvas, page, fields, omitted, palette, *, running=(), compact=False, opening=False):
    left, top, right, end = canvas.region
    editorial = not opening and getattr(canvas, "editorial", False)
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
    if (editorial and getattr(canvas, "guide", None) and not compact
            and not groups["title"] and not groups["lead"] and not page.lead):
        # A chapter label may already fill the frame. Keep an unbound,
        # full-width leaf heading visible instead of burying it in the breadcrumb.
        from .registered_fields import split_number
        candidates = [s for s in groups["subtitle"] if s["w"] >= page.width * .6
                      and (s.get("role") == "title" or "." in split_number(s["text"].strip())[0].rstrip(".)"))]
        if len(candidates) == 1 and candidates[0] is groups["subtitle"][-1]:
            groups["title"].append(groups["subtitle"].pop())
    end, pictures = _footer(canvas, footers, page, canvas.region, palette, gap)
    bar_left, bar_width = left, width
    vertical = None
    if compact and pictures and len(pictures) == len(footers) and len(groups["takeaway"]) == 1:
        # Keep horizontal insets and measured line boxes. Only trim vertical whitespace.
        spacing = max(4, round(gap * 2 / 3))
        padding = spacing // 2
        shared = _shared_footer(canvas, pictures, groups["takeaway"][0], unit+2, gap, padding)
        if shared is not None:
            bar_left, bar_width, pictures = shared
            end = canvas.region[3]
            vertical = spacing, padding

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
            context_size = max(14, unit - 2) if editorial else unit
            bottom = max(bottom, _context(canvas, groups["subtitle"], left+gap, top,
                                          title_width, palette, context_size, gap))
        top = bottom + (vertical[0] if vertical else gap)
    top = _strip(canvas, groups["title"], left+gap, top, width-2*gap, unit+7, gap,
                 palette.navy, vertical=vertical)
    top = _strip(canvas, groups["lead"], left, top, width, unit+4, gap,
                 palette.navy if editorial else palette.ink, palette.tint, vertical=vertical,
                 editorial=editorial, compact=compact, lead_palette=palette)
    end = _strip(canvas, groups["takeaway"], bar_left, end, bar_width, unit+2, gap, "#FFFFFF",
                 palette.tint if palette.navy == "#FFFFFF" else palette.navy,
                 bottom=True, vertical=vertical, editorial=editorial, compact=compact)
    if top >= end:
        raise LayoutError("Registered bands exceed the available body")
    return remaining, (left, top, right, end), pictures
