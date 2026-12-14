"""Typography for text-only opening, index and divider slides."""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from statistics import median

from .composite_objects import Palette, _picture
from .composition import Composition
from .design import WHITE, _Canvas, _NoRoom, _wrap
from .source_theme import _first, _mix, _tone


def _center(item):
    return item["y"] + item["h"] / 2


def _source_size(item):
    px = item.get("font_px")
    if isinstance(px, (int, float)) and isfinite(px) and px > 0:
        return px
    return item["h"] * .69 / (1 + item["text"].count("\n"))


def _rows(items):
    """Match labels to their descriptions by baseline region, even for overlapping boxes."""
    rows = []
    for item in sorted(items, key=_center):
        if rows:
            first = rows[-1][0]
            if _center(item) - _center(first) <= .55 * min(first["h"], item["h"]):
                rows[-1].append(item)
                continue
        rows.append([item])
    return [sorted(row, key=lambda s: s["x"]) for row in rows]


@dataclass(frozen=True)
class _Style:
    palette: Palette
    variant: str
    backdrop: bool
    light: bool
    unit: float

    def ink(self, item, color, *, light=False):
        if self.variant == "preserve":
            source = _first(item.get("font_color"))
            if source:
                return _tone(source, dark=not self.light)
        return WHITE if self.light or light else color

    def size(self, item, target, scale):
        # Keep a coherent type scale even when the source mixes explicit and inherited sizes.
        px = target * self.unit
        if self.variant == "preserve":
            px = min(px * 1.2, max(px * .68, _source_size(item)))
        return max(14, round(px * scale))


@dataclass(frozen=True)
class _Cell:
    item: dict
    left: float
    width: float
    size: int
    bold: bool
    color: str
    lines: int
    anchor: str

    @property
    def height(self):
        return self.lines * self.size * 1.32 + 1


def _measure(row, x, width, style, scale, *, title=None, index=False, footer=False,
             header=False, stops=None):
    """Resolve a row once so that adjacent cells always share a vertical center."""
    p = style.palette
    gap = min(24 * style.unit, width * .04)
    if stops is None:
        span = max(1, width + x - row[0]["x"])
        stops = [0, *((s["x"] - row[0]["x"]) / span for s in row[1:]), 1]
    result = []
    for i, item in enumerate(row):
        left = x + width * stops[i]
        available = width * (stops[i + 1] - stops[i]) - (gap if i + 1 < len(row) else 0)
        if available < 14:
            raise _NoRoom
        anchor = "start"
        if footer:
            target, bold, color = 18, False, p.ink
            if i or item["x"] >= x + width * .65:
                anchor = "end"
        elif item is title:
            target, bold, color = (34 if index else 66), True, p.navy
        elif index:
            if i == 0 and len(row) > 1 and len(item["text"]) <= 3:
                target, bold, color = 25, True, p.strong
            elif i == 0 or (i == 1 and len(row[0]["text"]) <= 3):
                target, bold, color = 30, True, p.navy
            else:
                target, bold, color = 18, False, p.ink
                if i == len(row) - 1 and len(item["text"]) <= 4:
                    anchor = "end"
        elif _center(item) < _center(title):
            target, bold, color = 23, True, p.blue
        elif "\n" in item["text"] or len(item["text"]) > 48:
            target, bold, color = 21, False, p.ink
        else:
            target, bold, color = 29, True, p.blue
        if style.variant == "preserve" and item is not title:
            bold = item.get("bold", bold)
        size = style.size(item, target, scale)
        # A long label should yield a little type size before breaking to a new line.
        natural = item["text"].count("\n") + 1
        for px in range(size, max(14, round(size * .84)) - 1, -1):
            if chunks := _wrap(item["text"], px, bold, available, natural):
                break
        else:
            chunks = _wrap(item["text"], px, bold, available, 24)
            if not chunks:
                raise _NoRoom
        result.append(_Cell(item, left, available, px, bold,
                            style.ink(item, color, light=header), len(chunks), anchor))
    return result


def _height(row):
    return max(cell.height for cell in row)


def _paint_row(c, cells, top, height, used):
    for cell in cells:
        item = cell.item
        if item["id"] in used:
            raise _NoRoom
        c.text(item["text"], cell.left, top, cell.width, height, cell.size,
               cell.color, cell.bold, cell.anchor, lines=cell.lines, minimum=cell.size)
        used.add(item["id"])


def _contents(c, rows, style, scale, x, width, bottom, used):
    p, h = style.palette, c.height
    # Only detach a masthead when its geometry differs from the repeating entries.
    head = bool(len(rows) > 1 and len(rows[0]) == 1 and (
        len(rows[1]) > 1 or _source_size(rows[0][0]) > 1.15 * _source_size(rows[1][0])
        or rows[1][0]["y"] - rows[0][0]["y"] > h * .12))
    band = style.variant == "template" and not style.backdrop
    top = h * .07
    if style.variant == "preserve":
        top = min(h * .15, max(h * .045, rows[0][0]["y"]))
    if head:
        mast = _measure(rows[0], x, width, style, scale, title=rows[0][0], index=True, header=band)
        mh = _height(mast)
        if band:
            c.rect(0, 0, c.width, top + mh + h * .03, p.navy)
        _paint_row(c, mast, top, mh, used)
        top += mh + h * .055
        rows = rows[1:]
    # Shared tab stops keep each column aligned irrespective of the text box widths.
    stops = {}
    for count in {len(row) for row in rows}:
        matching = [row for row in rows if len(row) == count]
        edges = [0]
        for i in range(1, count):
            ratio = median((r[i]["x"] - r[0]["x"]) / max(1, x + width - r[0]["x"])
                           for r in matching)
            if count == 2 and style.variant != "preserve":
                ratio = min(.89, max(.10 if all(len(r[0]["text"]) <= 3 for r in matching)
                                     else .31, ratio))
            edges.append(ratio)
        stops[count] = edges + [1]
    entries = [_measure(row, x, width, style, scale, index=True, stops=stops[len(row)])
               for row in rows]
    padding = (bottom - top - sum(map(_height, entries))) / len(entries)
    if padding < h * .012:
        raise _NoRoom
    rule = _mix(p.navy, WHITE, .82 if not style.light else .51)
    for cells in entries:
        height = _height(cells) + padding
        if style.variant == "template":
            c.rect(x - width * .025, top + height * .16, width * .006, height * .68,
                   p.accent if style.light else p.blue)
        else:
            c.line(x, top, x + width, top, rule)
        _paint_row(c, cells, top, height, used)
        top += height
    if style.variant != "template":
        c.line(x, bottom, x + width, bottom, rule)
        c.rect(x, bottom - 2, width * .09, 4, p.accent)


def _opening(c, rows, style, scale, x, width, bottom, used, role):
    p, w, h = style.palette, c.width, c.height

    def prominence(item):
        # A tall paragraph box may contain several wrapped lines at body size.
        size = _source_size(item) * (1.08 if item.get("bold") else 1)
        if len(item["text"]) > 64 and not item.get("font_px"):
            size *= .65
        return size, item["w"], -item["y"]

    title = max((s for row in rows for s in row), key=prominence)
    blocks = [_measure(row, x, width, style, scale, title=title) for row in rows]
    gap = h * .028 * scale
    total = sum(map(_height, blocks)) + gap * (len(blocks) - 1)
    top = h * .12
    if total > bottom - top:
        raise _NoRoom
    if style.variant == "preserve":
        # Anchor the entire stack on the source title, keeping its reading order.
        before = next(i for i, row in enumerate(rows) if title in row)
        start = _center(title) - sum(map(_height, blocks[:before])) - gap * before
        start -= _height(blocks[before]) / 2
    else:
        start = (h * (.46 if role == "cover" else .52)) - total / 2
    y = max(top, min(start, bottom - total))
    if style.variant == "template":
        c.rect(x - w * .028, y, w * .006, total, p.accent)
    else:
        c.rect(x, y - h * .044, width * .084, h * .007, p.accent)
    for cells in blocks:
        _paint_row(c, cells, y, _height(cells), used)
        y += _height(cells) + gap


def _paint(c, body, foot, style, role, scale, footer_top):
    p, w, h = style.palette, c.width, c.height
    x = w * (.07 if role == "contents" else .087)
    right = w - x
    if style.variant == "preserve":
        x = min(w * .21, max(w * .045, min(s["x"] for s in body)))
        right = w * .95
    if not style.backdrop:
        c.rect(0, 0, w, h, p.navy if style.light else WHITE)
        if role != "contents" and style.variant == "editorial":
            # A stepped outer edge leaves an uninterrupted field for the title.
            c.rect(w * .89, 0, w - w * .89, h, p.blue if style.light else p.tint)
            c.rect(w * .94, 0, w - w * .94, h * .68, p.accent if style.light else p.navy)
            c.rect(w * .89, h * .68, w * .05, h * .014, p.accent)
            right = w * .85
        elif role != "contents" and style.variant == "template":
            c.rect(0, 0, w, h * .84, p.stripe)
            c.rect(0, 0, w * .018, h, p.navy)
    used = set()
    bottom = min(h * (.966 if foot else .93), footer_top - h * .012)
    for row in reversed(_rows(foot)):
        cells = _measure(row, x, right - x, style, scale, footer=True)
        height = _height(cells)
        bottom -= height
        _paint_row(c, cells, bottom, height, used)
        bottom -= h * .015
    if foot:
        bottom -= h * .038
    rows = _rows(body)
    if role == "contents":
        _contents(c, rows, style, scale, x, right - x, bottom, used)
    else:
        _opening(c, rows, style, scale, x, right - x, bottom, used, role)
    return used


def paint_feature(c: _Canvas, page: Composition, palette: Palette, *, role, backdrop,
                  design) -> set[str] | None:
    """Commit a complete feature layout or leave the caller's canvas untouched."""
    if (role not in ("cover", "contents", "section") or page.grids
            or (page.width, page.height) != (c.width, c.height)):
        return None
    items = page.heading + ((page.lead,) if page.lead is not None else ()) + page.elements
    ids = {s["id"] for s in items}
    if len(ids) != len(items) or any(not isinstance(key, str) or not key for key in ids):
        return None
    body, foot, decorations, pictures = [], [], set(), []
    for s in items:
        if s["kind"] == "image" and s.get("role") == "footer":
            pictures.append(s)
        elif s["kind"] in ("shape", "line") and not s.get("text"):
            decorations.add(s["id"])
        elif (s["kind"] == "text" and isinstance(s.get("text"), str)
              and s["text"].strip() and "\r" not in s["text"]):
            at_bottom = role != "contents" and s["y"] >= page.height * .89
            group = foot if s.get("role") == "footer" or at_bottom else body
            group.append(s)
        else:
            return None
    if not body:
        return None
    design = design or {}
    variant = design.get("variant", "editorial")
    light = bool(design.get("light_ink")) if backdrop else role == "section" and variant == "editorial"
    style = _Style(palette, variant, backdrop, light, min(c.width / 1280, c.height / 720))
    for scale in (1, .9, .8, .7, .6, .5):
        stage = _Canvas(c.width, c.height)
        try:
            footer_top = min((item["y"] for item in pictures), default=c.height)
            used = _paint(stage, body, foot, style, role, scale, footer_top)
            for pic in pictures:
                _picture(stage, pic, tuple(pic[key] for key in ("x", "y", "w", "h")))
                used.add(pic["id"])
        except _NoRoom:
            continue
        except ValueError:
            return None
        if (used | decorations) != ids:
            return None
        # Canvas measures literal spaces, including source indentation and padded runs.
        c.parts.extend(part.replace("<text ", '<text xml:space="preserve" ', 1)
                       for part in stage.parts[1:])
        c.wraps += stage.wraps
        c.min_size = min(c.min_size, stage.min_size)
        c.pressure = max(c.pressure, stage.pressure)
        return ids
    return None
