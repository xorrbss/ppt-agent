"""Measured opening-page typography inside an already reserved light body.

Only projected body occurrences participate. The caller owns the frame, bands,
backdrop placement and final admission. Unsupported scenes leave the canvas intact.
"""
from __future__ import annotations

from copy import copy
from dataclasses import replace
from math import ceil, isfinite

from .composite_objects import _color, _picture
from .composition import LayoutError
from .design import _NoRoom
from .feature_pages import _Cell, _center, _height, _paint_row, _rows, _source_size


def opening_palette(palette, dark):
    """Use a light foreground only on the region measured as dark."""
    if not dark:
        return palette
    from .source_theme import _mix
    return replace(palette, navy="#FFFFFF", ink=_mix(palette.navy, "#FFFFFF", .94),
                   blue=_mix(palette.blue, "#FFFFFF", .68), tint=palette.navy)


def _cell(c, item, x, width, size, color, bold, *, anchor="start", extra=0):
    """Use the same registered face, explicit breaks and pitch as BodyCanvas.text."""
    value = item["text"]
    limit = value.count("\n") + 1 + extra
    if width <= 0:
        raise _NoRoom
    lines = c.wrap(value, size, bold, width, limit, balance=c.balance_tail)
    if not lines or "".join(lines) != value.replace("\n", ""):
        raise _NoRoom
    cell = _Cell(item, x, width, size, bold, color, len(lines), anchor)
    ink = max(c.advance(line, size, bold) for line in lines)
    if ink > width:
        raise _NoRoom
    return cell, ink


def _contents(c, rows, p, left, width, scale):
    """One measured tab stop, even when source description boxes overlap labels."""
    label = max(20, round(27 * scale))
    detail = max(16, round(19 * scale))
    gap = width * .036
    natural = max(c.advance(line, label, True) for row in rows if len(row) == 2
                  for line in row[0]["text"].split("\n"))
    column = min(width * .43, max(width * .16, ceil(natural) + 1))
    for row in rows:
        if len(row) == 1:
            yield [_cell(c, row[0], left, width, label, p.navy, True, extra=1)]
        else:
            yield [_cell(c, row[0], left, column, label, p.navy, True, extra=1),
                   _cell(c, row[1], left+column+gap, width-column-gap,
                         detail, p.ink, False, extra=2)]


def _inline_picture(rows, items):
    """An image between two labels on the same source line fixes their baseline region."""
    for row in rows:
        if len(row) != 2:
            continue
        a, b = row
        matches = [s for s in items if s["kind"] == "image"
                   and a["x"] + a["w"] <= s["x"] + 1 and s["x"] + s["w"] <= b["x"] + 1
                   and abs(_center(s) - _center(a)) <= (s["h"] + a["h"]) / 2
                   and abs(_center(s) - _center(b)) <= (s["h"] + b["h"]) / 2]
        if len(matches) == 1:
            return matches[0]
    return None


def _opening(c, rows, p, left, width, scale, cover, picture):
    # Preserve the source's visual emphasis without pulling the frame title
    # back into the body. A paragraph's tall rectangle is not a font size.
    major = max(range(len(rows)), key=lambda i: max(map(_source_size, rows[i])))
    for index, row in enumerate(rows):
        if index == major:
            size = max(28, round((54 if cover else 50) * scale))
            color, bold = p.navy, True
        elif index < major:
            size, color, bold = max(18, round(25 * scale)), p.blue, True
        else:
            size, color, bold = max(17, round(22 * scale)), p.ink, False
        if len(row) == 1:
            yield [_cell(c, row[0], left, width, size, color, bold,
                         anchor="middle" if cover else "start", extra=int(index != major))]
        elif picture is not None:
            gap = max(6, width * .012)
            right = picture["x"] + picture["w"] + gap
            yield [_cell(c, row[0], left, picture["x"]-gap-left, size, color, bold, anchor="end"),
                   _cell(c, row[1], right, left+width-right, size, p.blue, bold)]
        else:
            # A paired cover line has two independent source occurrences.
            # Align their inner edges rather than inserting synthetic separators.
            side = width * .47
            yield [_cell(c, row[0], left, side, size, color, bold, anchor="end"),
                   _cell(c, row[1], left+width-side, side, size, p.blue, bold)]


def _cover_column(c, rows, p, region, factor):
    """Set the cover context, paired attribution and detached closing line on one axis."""
    left, top, right, bottom = region
    width, height = right-left, bottom-top
    em = min(c.height * .04, width / 14, height / 7, 42) * factor
    subtitles = getattr(c, "cover_subtitles", ())
    # Recognize a closing line by its separation from the main block. A date
    # need not use a particular language, calendar or punctuation.
    closing = False
    if len(rows) > 1 and len(rows[-1]) == 1:
        last = rows[-1][0]
        previous = rows[-2]
        gap = last["y"] - max(s["y"] + s["h"] for s in previous)
        closing = gap > max(s["h"] for s in previous) and last["id"] not in subtitles

    blocks = []
    for i, row in enumerate(rows):
        if closing and i == len(rows)-1:
            size, color, bold = max(18, round(.62 * em)), p.ink, False
        elif any(s["id"] in subtitles for s in row):
            size, color, bold = max(23, round(em)), p.blue, True
        else:
            size, color, bold = max(21, round(.82 * em)), p.navy, True
        if len(row) == 1:
            blocks.append([_cell(c, row[0], left, width, size, color, bold, extra=1)])
        else:
            # Keep a pair together rather than expanding a short line to the
            # whole body width. The original left and right occurrences remain distinct.
            first = ceil(max(c.advance(line, size, bold) for line in row[0]["text"].split("\n"))) + 1
            offset = first + size * .8
            if offset >= width:
                raise _NoRoom
            blocks.append([_cell(c, row[0], left, first, size, color, bold),
                           _cell(c, row[1], left+offset, width-offset, size, p.blue, bold)])

    heights = [_height([cell for cell, _ in block]) for block in blocks]
    free = height - sum(heights)
    if free < max(10, em * .42) * (len(blocks)+1):
        raise _NoRoom
    margin = min(free / (len(blocks)+1), em * .42)
    y = top + margin
    gap = min(2 * em, (free - 2*margin) / max(1, len(blocks)-1))
    positions, occupied = {}, []
    for i, (block, h) in enumerate(zip(blocks, heights, strict=True)):
        if closing and i == len(blocks)-1:
            y = bottom - margin - h
        for cell, ink in block:
            positions[cell.item["id"]] = cell, y, h
            occupied.append((cell.left, y, cell.left+ink, y+h))
        y += h + gap
    return positions, occupied


def _layout(c, rows, p, role, region, factor, picture):
    left, top, right, end = region
    width, height = right-left, end-top
    index = role == "contents"
    scale = min(width / 1120, height / 520, 1.5) * factor
    inset = width * (.027 if index or picture is not None else .055)
    args = c, rows, p, left+inset, width-2*inset, scale
    blocks = list(_contents(*args) if index else _opening(*args, role == "cover", picture))
    heights = [_height([cell for cell, _ in block]) for block in blocks]
    free = height - sum(heights)
    if free < max(6, height * .014) * (len(blocks)+1):
        raise _NoRoom

    # The index receives even inter-row space. Keep sparse dividers together
    # and preserve larger source gaps between the main line and attribution.
    if index:
        gaps = [free / (len(rows)+1)] * (len(rows)-1)
    else:
        gaps = []
        for upper, lower in zip(rows, rows[1:]):
            distance = min(s["y"] for s in lower) - max(s["y"]+s["h"] for s in upper)
            gaps.append(max(.035*height, min(.18*height, distance)))
        if gaps:
            budget = free * len(gaps) / (len(gaps)+1)
            shrink = min(1., budget / sum(gaps))
            gaps = [g * shrink for g in gaps]
    y = top + (free-sum(gaps)) * (.5 if index else .44)
    if picture is not None:
        pair = next(i for i, row in enumerate(rows) if len(row) == 2)
        y = _center(picture) - heights[pair]/2 - sum(heights[:pair]) - sum(gaps[:pair])
        if y < top or y + sum(heights) + sum(gaps) > end:
            raise _NoRoom
    positions, occupied = {}, []
    for block, h, gap in zip(blocks, heights, [*gaps, 0], strict=True):
        for cell, ink in block:
            x = cell.left + (cell.width-ink) * {"start": 0, "middle": .5, "end": 1}[cell.anchor]
            positions[cell.item["id"]] = cell, y, h
            occupied.append((x, y, x+ink, y+h))
        y += h + gap
    return positions, occupied


def _graphic(item):
    if item.get("geometry") or item.get("overlays") or item.get("text"):
        return None
    kind, primitive = item["kind"], item.get("primitive")
    if kind == "image":
        if (isinstance(item.get("blob"), bytes) and item["blob"]
                and item.get("mime") in {"image/png", "image/jpeg", "image/webp", "image/gif"}):
            return "image"
    elif kind == "line" or (kind == "shape" and primitive == "line"):
        if (primitive in (None, "line", "straightConnector1")
                and min(item["w"], item["h"]) <= 1 < max(item["w"], item["h"])):
            return "line"
    elif kind == "shape" and primitive == "rect" and item.get("fill") and not item.get("connector"):
        fill = item["fill"]
        if (isinstance(fill, str) and len(fill) == 7 and fill.startswith("#")
                and all(c in "0123456789abcdefABCDEF" for c in fill[1:])):
            return "rect"
    return None


def cover_column_items(items):
    """Limit cover reflow to plain text and movable horizontal separators."""
    for s in items:
        if s.get("role") == "footer":
            continue
        if s.get("group_id") or s.get("geometry") or s.get("overlays"):
            return False
        if s["kind"] == "text" and not s.get("fill"):
            continue
        if _graphic(s) != "line" or s.get("connector") or s["h"] > 1:
            return False
    return True


def _place_rules(items, graphics, positions, region):
    """Keep horizontal dividers between their original rows after fitting."""
    left, top, right, bottom = region
    texts = [s for s in items if s["id"] in positions]
    placed = []
    for s in items:
        if (graphics.get(s["id"]) != "line" or s["h"] > 1
                or s["w"] < .25 * (right-left) or s.get("connector")):
            placed.append(s)
            continue
        y = _center(s)
        above, below = [], []
        for t in texts:
            _, start, height = positions[t["id"]]
            (above if _center(t) < y else below).append((start, start+height))
        lo = max((end for _, end in above), default=top)
        hi = min((start for start, _ in below), default=bottom)
        if lo + 8 > hi:
            raise _NoRoom
        y = (lo+hi)/2 if above and below else max(lo+1, min(hi-1, y))
        x = max(left+1, s["x"])
        width = min(right-1, s["x"]+s["w"]) - x
        if width <= 1:
            raise _NoRoom
        placed.append(dict(s, x=x, w=width, y=y-s["h"]/2))
    return placed



def _clear(item, kind, occupied, region):
    x, y, w, h = (item[key] for key in ("x", "y", "w", "h"))
    if kind == "image":
        x, y, w, h = map(round, (x, y, w, h))
    l, t, r, b = region
    pad = .5 if kind == "line" else 0
    if not (l+pad <= x and t+pad <= y and x+w <= r-pad and y+h <= b-pad):
        return False
    return all(x+w+3 <= a or x >= z+3 or y+h+3 <= u or y >= v+3 for a, u, z, v in occupied)


def _paint(c, items, positions, graphics, palette):
    # Emit in source order. In particular, preserve image order for receipts
    # and keep existing band parts and font-fit records outside the stage.
    stage = copy(c)
    stage.parts, stage.fits = [], []
    used = set()
    for item in items:
        key = item["id"]
        if key in positions:
            cell, top, height = positions[key]
            _paint_row(stage, (cell,), top, height, used)
            continue
        kind = graphics[key]
        box = tuple(item[k] for k in ("x", "y", "w", "h"))
        if kind == "image":
            _picture(stage, item, box)
        elif kind == "line":
            x, y, w, h = box
            stage.line(x, y, x+w, y+h, palette.blue)
        else:
            stage.rect(*box, _color(item["fill"], palette))
        used.add(key)
    if len(used) != len(items):
        raise _NoRoom
    c.parts.extend(part.replace("<text ", '<text xml:space="preserve" ', 1) for part in stage.parts)
    c.fits.extend(stage.fits)
    c.min_size = stage.min_size


def paint_registered_opening(c, body, palette, role, region, *, artwork=False) -> bool:
    """Paint all remaining source occurrences once, or yield to registered body layout."""
    if role not in ("cover", "contents", "section") or body.grids or body.heading or body.lead:
        return False
    if (body.width, body.height) != (c.width, c.height) or tuple(c.region) != tuple(region):
        return False
    left, top, right, end = region
    if not (0 <= left < right <= c.width and 0 <= top < end <= c.height):
        return False
    texts, graphics, seen = [], {}, set()
    for item in body.elements:
        key = item.get("id")
        if (not isinstance(key, str) or not key or key in seen or item.get("role") == "footer"
                or not all(isfinite(item[k]) for k in ("x", "y", "w", "h"))
                or min(item["w"], item["h"]) < 0):
            return False
        seen.add(key)
        if item["kind"] == "text":
            value = item.get("text")
            if (not isinstance(value, str) or not value.strip()
                    or any(ord(char) < 32 and char not in "\n\t" for char in value)
                    or item.get("fill") or item.get("geometry") or item.get("overlays")
                    or min(item["w"], item["h"]) <= 0):
                return False
            texts.append(item)
        else:
            kind = _graphic(item)
            if not kind:
                return False
            graphics[key] = kind
    rows = _rows(texts)
    if not rows or any(len(row) > 2 or (len(row) == 2 and row[0]["x"] >= row[1]["x"]) for row in rows):
        return False
    pairs = [row for row in rows if len(row) == 2]
    if role == "contents":
        # Both columns need a common ordering, with optional single rows
        # only outside the repeated entries.
        if (len(pairs) < 2 or any(len(row) != 2 for row in rows[1:-1])
                or max(a["x"] for a, _ in pairs) >= min(b["x"] for _, b in pairs)):
            return False
    elif pairs and (role != "cover" or len(pairs) > 1):
        return False
    picture = _inline_picture(rows, body.elements) if role == "cover" else None
    if role == "cover" and artwork and not picture and set(graphics.values()) <= {"line"}:
        # Leave the picture visible beside short attribution lines. Retain all
        # original occurrences, including paired source labels, in reading order.
        column = [[item] for row in rows for item in row]
        narrow = (left, top, left + (right-left)*.53, end)
        try:
            positions, occupied = _layout(c, column, palette, role, narrow, 1., None)
            items = _place_rules(body.elements, graphics, positions, region)
            if all(_clear(s, graphics[s["id"]], occupied, region)
                   for s in items if s["id"] in graphics):
                _paint(c, items, positions, graphics, palette)
                return True
        except (_NoRoom, LayoutError):
            pass
    editorial = (role == "cover" and getattr(c, "editorial", False)
                 and not artwork and cover_column_items(body.elements))
    for factor in (1., .92, .84, .76, .68, .60):
        try:
            if editorial:
                positions, occupied = _cover_column(c, rows, palette, region, factor)
            else:
                positions, occupied = _layout(c, rows, palette, role, region, factor, picture)
            items = _place_rules(body.elements, graphics, positions, region)
            if any(not _clear(item, graphics[item["id"]], occupied, region)
                   for item in items if item["id"] in graphics):
                continue
            _paint(c, items, positions, graphics, palette)
            return True
        except _NoRoom:
            continue
        except LayoutError:
            return False
    return False

